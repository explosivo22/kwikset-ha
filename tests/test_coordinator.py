"""Tests for the Home coordinator: first refresh, live updates, polling and devices."""

import asyncio
import dataclasses
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

from aiokwikset import (
    ApiError,
    ConnectionState,
    HistoryPage,
    HomeDevices,
    KwiksetConnectionError,
    ReauthRequiredError,
    SharedUser,
    SubscriptionError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.kwikset import async_remove_config_entry_device
from custom_components.kwikset.const import CONF_REFRESH_INTERVAL, DOMAIN
from custom_components.kwikset.coordinator import (
    CONNECTED_INTERVAL,
    HISTORY_COOLDOWN,
    HISTORY_SIZE,
    SHARED_USERS_COOLDOWN,
)
from homeassistant.components.lock import LockState
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_state_report_event,
)

from .common import (
    MOCK_DEVICE_ID,
    MOCK_HOME_ID,
    LiveUpdates,
    device_event,
    load_model,
    load_models,
    reauth_flows,
    recorded_home_event,
    shared_users,
)

LOCK_ENTITY = "lock.lock_1"
ACCESS_CODES = "sensor.lock_1_access_codes"
NEW_DEVICE_ID = "device-0002"

pytestmark = pytest.mark.usefixtures("mock_setup_library")


def _with_new_lock(home: HomeDevices) -> HomeDevices:
    """Return ``home`` with a second Lock added."""
    second = dataclasses.replace(home.locks[0], device_id=NEW_DEVICE_ID, name="Lock 2")
    return dataclasses.replace(home, locks=[*home.locks, second])


def _only_new_lock(home: HomeDevices) -> HomeDevices:
    """Return ``home`` with its Lock replaced by another one."""
    return dataclasses.replace(home, locks=_with_new_lock(home).locks[1:])


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move time on by ``delta`` and run what it makes due."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _last_reported(hass: HomeAssistant) -> datetime:
    """Return when the lock entity's state was last written.

    The time itself: HA moves it on the same state object when a write changes nothing.
    """
    state = hass.states.get(LOCK_ENTITY)
    assert state is not None
    return state.last_reported


@pytest.mark.parametrize(
    ("call", "error", "state"),
    [
        ("get_devices", ReauthRequiredError("refused"), ConfigEntryState.SETUP_ERROR),
        ("get_devices", KwiksetConnectionError("down"), ConfigEntryState.SETUP_RETRY),
        ("get_devices", ApiError(500, None, "error"), ConfigEntryState.SETUP_RETRY),
        ("details", ReauthRequiredError("refused"), ConfigEntryState.SETUP_ERROR),
        ("history", ReauthRequiredError("refused"), ConfigEntryState.SETUP_ERROR),
        ("subscribe", ReauthRequiredError("refused"), ConfigEntryState.SETUP_ERROR),
        ("subscribe", KwiksetConnectionError("down"), ConfigEntryState.SETUP_RETRY),
        ("subscribe", SubscriptionError("refused"), ConfigEntryState.SETUP_RETRY),
        ("subscribe", ApiError(500, None, "error"), ConfigEntryState.SETUP_RETRY),
        ("subscribe_home", SubscriptionError("refused"), ConfigEntryState.SETUP_RETRY),
        (
            "subscribe_home",
            ReauthRequiredError("refused"),
            ConfigEntryState.SETUP_ERROR,
        ),
    ],
)
async def test_first_refresh_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    call: str,
    error: Exception,
    state: ConfigEntryState,
) -> None:
    """A failed first refresh retries later, or starts reauth for refused tokens."""
    target = {
        "get_devices": mock_client.homes.get_devices,
        "details": mock_client.devices.get,
        "history": mock_client.history.get,
        "subscribe": mock_client.subscriptions.subscribe_device,
        "subscribe_home": mock_client.subscriptions.subscribe_home,
    }[call]
    target.side_effect = error
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is state
    assert reauth_flows(hass, mock_config_entry) == (
        1 if state is ConfigEntryState.SETUP_ERROR else 0
    )
    mock_client.close.assert_awaited_once()


@pytest.mark.parametrize(
    "error", [KwiksetConnectionError("down"), ApiError(500, None, "error")]
)
@pytest.mark.parametrize("call", ["history", "details"])
async def test_unreadable_history_or_details_does_not_fail_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    error: Exception,
    call: str,
) -> None:
    """History feeds later entities and details only diagnostics: the Lock still loads."""
    {"history": mock_client.history.get, "details": mock_client.devices.get}[
        call
    ].side_effect = error
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(LOCK_ENTITY) is not None


async def test_setup_reads_every_lock(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """Setup reads the Home's Locks, each Lock's details and its latest history."""
    mock_client.homes.get_devices.assert_awaited_once_with(init_integration.unique_id)
    mock_client.devices.get.assert_awaited_once_with(MOCK_DEVICE_ID)
    mock_client.history.get.assert_awaited_once_with(MOCK_DEVICE_ID, top=HISTORY_SIZE)
    state = hass.states.get(LOCK_ENTITY)
    assert state is not None
    assert state.state == LockState.LOCKED


async def test_unreadable_details_keep_the_last_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """A poll that can't read a Lock's details keeps the Lock and its last details."""
    mock_client.devices.get.side_effect = ApiError(404, None, "missing")

    await _advance(hass, freezer, CONNECTED_INTERVAL)

    assert mock_client.devices.get.await_count == 2
    state = hass.states.get(LOCK_ENTITY)
    assert state is not None
    assert state.state == LockState.LOCKED


def _device(hass: HomeAssistant) -> dr.DeviceEntry:
    """Return the Lock's device."""
    [entry] = hass.config_entries.async_entries(DOMAIN)
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, MOCK_DEVICE_ID), entry.entry_id
    )
    assert device is not None
    return device


@pytest.mark.usefixtures("init_integration")
async def test_live_rename_and_firmware_reach_the_device(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """A Lock renamed or updated live shows its new name and firmware on its device.

    A name the user gave the device stays.
    """
    dr.async_get(hass).async_update_device(_device(hass).id, name_by_user="Mine")

    live_updates.push(device_event(devicename="Back Door", firmwareversion="9.9.9"))
    await hass.async_block_till_done()

    device = _device(hass)
    assert (device.name, device.sw_version, device.name_by_user) == (
        "Back Door",
        "9.9.9",
        "Mine",
    )


async def test_polled_rename_reaches_the_device(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """A rename a poll finds shows on the device too."""
    home = mock_client.homes.get_devices.return_value
    renamed = dataclasses.replace(home.locks[0], name="Back Door")
    mock_client.homes.get_devices.return_value = dataclasses.replace(
        home, locks=[renamed]
    )

    await _advance(hass, freezer, CONNECTED_INTERVAL)

    assert _device(hass).name == "Back Door"


@pytest.mark.usefixtures("init_integration")
async def test_live_update_with_a_code_and_a_setting_writes_once(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """An update that finds a code and changes the battery updates each entity once."""
    writes: list[str] = []

    @callback
    def _record(event: Event[Any]) -> None:
        writes.append(str(event.event_type))

    async_track_state_change_event(hass, ACCESS_CODES, _record)
    async_track_state_report_event(hass, ACCESS_CODES, _record)

    live_updates.push(
        device_event(
            operationtype="SyncAccessCode",
            accesscodebyindex="ab1207ff",
            batterypercentage=12,
        )
    )
    await hass.async_block_till_done()

    assert writes == [EVENT_STATE_CHANGED]


@pytest.mark.usefixtures("init_integration")
async def test_live_update_changes_state_without_a_poll(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """A lock status pushed live shows at once; the Home is not read again."""
    live_updates.push(device_event(devicestatus="Unlocked"))
    await hass.async_block_till_done()

    state = hass.states.get(LOCK_ENTITY)
    assert state is not None
    assert state.state == LockState.UNLOCKED
    mock_client.homes.get_devices.assert_awaited_once()


@pytest.mark.usefixtures("init_integration")
async def test_live_update_without_a_change_writes_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, live_updates: LiveUpdates
) -> None:
    """An update that repeats what the Lock already reports leaves its state alone."""
    reported = _last_reported(hass)
    freezer.tick(timedelta(seconds=1))

    live_updates.push(device_event(devicestatus="Locked", batterypercentage=None))
    await hass.async_block_till_done()

    assert _last_reported(hass) == reported


async def test_live_lock_status_change_reads_history_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """A burst of Lock status changes reads the Lock's history once, after a pause."""
    newer = load_model(HistoryPage, "history_v4.json")
    newer = dataclasses.replace(newer, events=newer.events[1:])
    mock_client.history.get.return_value = newer

    live_updates.push(device_event(devicestatus="Unlocked"))
    live_updates.push(device_event(devicestatus="Locked"))
    await hass.async_block_till_done()
    assert mock_client.history.get.await_count == 1

    await _advance(hass, freezer, timedelta(seconds=HISTORY_COOLDOWN + 1))
    assert mock_client.history.get.await_count == 2


async def test_live_history_read_after_a_poll_stored_it_writes_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """History a poll already stored while the live read was out changes nothing."""
    newer = load_model(HistoryPage, "history_v4.json")
    newer = dataclasses.replace(newer, events=newer.events[1:])
    release = asyncio.Event()

    async def _read(device_id: str, *, top: int) -> HistoryPage:
        if mock_client.history.get.await_count == 2:
            # The live read waits; the poll's read returns at once
            await release.wait()
        return newer

    mock_client.history.get.side_effect = _read
    live_updates.push(device_event(devicestatus="Unlocked"))
    await _advance(hass, freezer, timedelta(seconds=HISTORY_COOLDOWN + 1))
    await _advance(hass, freezer, CONNECTED_INTERVAL)
    assert mock_client.history.get.await_count == 3
    reported = _last_reported(hass)

    freezer.tick(timedelta(seconds=1))
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _last_reported(hass) == reported


async def test_live_history_read_refused_starts_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """Refused tokens while reading history after a live update start reauth."""
    mock_client.history.get.side_effect = ReauthRequiredError("refused")

    live_updates.push(device_event(devicestatus="Unlocked"))
    await _advance(hass, freezer, timedelta(seconds=HISTORY_COOLDOWN + 1))

    assert reauth_flows(hass, init_integration) == 1


@pytest.mark.usefixtures("init_integration")
async def test_live_update_for_unknown_lock_reads_the_home(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """A live update for a Lock the Home didn't list reads the device list again."""
    mock_client.homes.get_devices.return_value = _with_new_lock(
        mock_client.homes.get_devices.return_value
    )

    live_updates.push(device_event(NEW_DEVICE_ID, operationtype="AddDevice"))
    await hass.async_block_till_done()

    assert mock_client.homes.get_devices.await_count == 2
    assert hass.states.get("lock.lock_2") is not None


@pytest.mark.usefixtures("init_integration")
async def test_live_update_for_another_home_is_ignored(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """The subscription covers every Home; another Home's Lock reads nothing here."""
    live_updates.push(device_event(NEW_DEVICE_ID, devicestatus="Unlocked"))
    await hass.async_block_till_done()

    mock_client.homes.get_devices.assert_awaited_once()
    assert hass.states.get("lock.lock_2") is None


@pytest.mark.usefixtures("init_integration")
async def test_live_removal_reads_the_home(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """A Lock removed live is gone once the Home's device list is read again."""
    mock_client.homes.get_devices.return_value = _only_new_lock(
        mock_client.homes.get_devices.return_value
    )

    live_updates.push(device_event(operationtype="RemoveDevice"))
    await hass.async_block_till_done()

    assert mock_client.homes.get_devices.await_count == 2
    assert hass.states.get(LOCK_ENTITY) is None


async def test_polls_every_15_minutes_while_connected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """While live updates are connected the Home is read every 15 minutes."""
    live_updates.set_state(ConnectionState.CONNECTED)
    await _advance(hass, freezer, timedelta(minutes=14))
    assert mock_client.homes.get_devices.await_count == 1

    await _advance(hass, freezer, timedelta(minutes=1, seconds=1))
    assert mock_client.homes.get_devices.await_count == 2


@pytest.mark.parametrize(
    ("option", "interval"), [(None, 30), (120, 120), (15, 30), (2000, 900)]
)
async def test_reconnecting_polls_at_the_refresh_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
    option: int | None,
    interval: int,
) -> None:
    """While live updates reconnect, the Home is read at once, then at the interval.

    The interval is the option held to 30 to 900 seconds; 0.8 once allowed 15.
    """
    mock_config_entry.add_to_hass(hass)
    if option is not None:
        hass.config_entries.async_update_entry(
            mock_config_entry, options={CONF_REFRESH_INTERVAL: option}
        )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    live_updates.set_state(ConnectionState.RECONNECTING)
    await hass.async_block_till_done()
    assert mock_client.homes.get_devices.await_count == 2

    # The coordinator rounds its schedule down to the second, so allow one either way
    await _advance(hass, freezer, timedelta(seconds=interval - 2))
    assert mock_client.homes.get_devices.await_count == 2
    await _advance(hass, freezer, timedelta(seconds=3))
    assert mock_client.homes.get_devices.await_count == 3


async def test_drop_after_stop_reads_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """Once HA stops, a drop reads nothing, then or later: HA closes the session last.

    HA's own state is already not_running when the session closes, so the test keeps
    it running: only the stop event may stop the reads.
    """
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    live_updates.set_state(ConnectionState.RECONNECTING)
    await hass.async_block_till_done()
    await _advance(hass, freezer, CONNECTED_INTERVAL)

    assert mock_client.homes.get_devices.await_count == 1


async def test_reconnected_refreshes_once_then_polls_slowly(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """After a drop, connecting again reads the Home once, then every 15 minutes."""
    live_updates.set_state(ConnectionState.RECONNECTING)
    await hass.async_block_till_done()
    # The drop's own refresh starts a debounce; let it pass
    await _advance(hass, freezer, timedelta(seconds=11))
    calls = mock_client.homes.get_devices.await_count

    live_updates.set_state(ConnectionState.CONNECTED)
    await hass.async_block_till_done()
    assert mock_client.homes.get_devices.await_count == calls + 1

    await _advance(hass, freezer, timedelta(minutes=5))
    assert mock_client.homes.get_devices.await_count == calls + 1
    await _advance(hass, freezer, CONNECTED_INTERVAL)
    assert mock_client.homes.get_devices.await_count == calls + 2


@pytest.mark.usefixtures("init_integration")
async def test_connected_without_a_drop_does_not_refresh(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """Connecting for the first time, or other states, read nothing extra."""
    live_updates.set_state(ConnectionState.CONNECTING)
    live_updates.set_state(ConnectionState.CONNECTED)
    live_updates.set_state(ConnectionState.CLOSED)
    await hass.async_block_till_done()

    mock_client.homes.get_devices.assert_awaited_once()


async def test_subscription_error_polls_as_if_reconnecting(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """A subscription error reads the Home, then polls at the interval; once is enough."""
    live_updates.fail(SubscriptionError("stopped", error_type="ServerError"))
    live_updates.fail(SubscriptionError("stopped again"))
    await hass.async_block_till_done()
    assert mock_client.homes.get_devices.await_count == 2

    await _advance(hass, freezer, timedelta(seconds=31))
    assert mock_client.homes.get_devices.await_count == 3


async def test_auth_failed_starts_reauth(
    hass: HomeAssistant, init_integration: MockConfigEntry, live_updates: LiveUpdates
) -> None:
    """Live updates refused for the tokens start reauth."""
    live_updates.set_state(ConnectionState.AUTH_FAILED)
    await hass.async_block_till_done()

    assert reauth_flows(hass, init_integration) == 1


@pytest.mark.parametrize(
    "error", [KwiksetConnectionError("down"), ApiError(500, None, "error")]
)
async def test_failed_poll_makes_entities_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    error: Exception,
) -> None:
    """A poll that fails leaves the Lock unavailable until one works again."""
    mock_client.homes.get_devices.side_effect = error
    await _advance(hass, freezer, CONNECTED_INTERVAL)
    state = hass.states.get(LOCK_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    mock_client.homes.get_devices.side_effect = None
    await _advance(hass, freezer, CONNECTED_INTERVAL)
    state = hass.states.get(LOCK_ENTITY)
    assert state is not None
    assert state.state == LockState.LOCKED


async def test_poll_refused_starts_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """Tokens refused during a poll start reauth."""
    mock_client.homes.get_devices.side_effect = ReauthRequiredError("refused")

    await _advance(hass, freezer, CONNECTED_INTERVAL)

    assert reauth_flows(hass, init_integration) == 1


async def test_new_lock_is_added(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A Lock that joins the Home gets its device and entities on the next poll."""
    mock_client.homes.get_devices.return_value = _with_new_lock(
        mock_client.homes.get_devices.return_value
    )

    await _advance(hass, freezer, CONNECTED_INTERVAL)

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, NEW_DEVICE_ID), init_integration.entry_id
    )
    assert hass.states.get("lock.lock_2") is not None
    assert hass.states.get("binary_sensor.lock_2_connectivity") is not None


async def test_lock_leaving_is_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A Lock gone from the Home loses its device and entities; one coming back returns.

    The Home's own device stays.
    """
    home = mock_client.homes.get_devices.return_value
    mock_client.homes.get_devices.return_value = _only_new_lock(home)

    await _advance(hass, freezer, CONNECTED_INTERVAL)

    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_DEVICE_ID), init_integration.entry_id
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_HOME_ID), init_integration.entry_id
    )
    assert entity_registry.async_get(LOCK_ENTITY) is None

    mock_client.homes.get_devices.return_value = home
    await _advance(hass, freezer, CONNECTED_INTERVAL)
    assert entity_registry.async_get(LOCK_ENTITY) is not None


async def test_empty_lock_list_removes_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A Home answering with no Locks leaves them unavailable but keeps their devices."""
    home = mock_client.homes.get_devices.return_value
    mock_client.homes.get_devices.return_value = dataclasses.replace(home, locks=[])

    await _advance(hass, freezer, CONNECTED_INTERVAL)

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_DEVICE_ID), init_integration.entry_id
    )
    assert entity_registry.async_get(LOCK_ENTITY) is not None
    state = hass.states.get(LOCK_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_remove_device_only_once_gone(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A Lock's device can be removed by hand only when the Home no longer has it.

    The Home's own device can't be removed while the entry is loaded.
    """
    present = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_DEVICE_ID), init_integration.entry_id
    )
    home = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_HOME_ID), init_integration.entry_id
    )
    gone = device_registry.async_get_or_create(
        config_entry_id=init_integration.entry_id,
        identifiers={(DOMAIN, "device-gone")},
    )
    assert present is not None
    assert home is not None

    assert not await async_remove_config_entry_device(hass, init_integration, present)
    assert not await async_remove_config_entry_device(hass, init_integration, home)
    assert await async_remove_config_entry_device(hass, init_integration, gone)


async def test_unload_stops_live_updates(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """Unloading stops each subscription and the state listener."""
    subscriptions = mock_client.subscriptions
    stops = [
        subscriptions.subscribe_device.return_value,
        subscriptions.subscribe_home.return_value,
    ]
    remove_listener = subscriptions.add_state_listener.return_value

    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    for unsubscribe in stops:
        unsubscribe.assert_awaited_once_with()
    remove_listener.assert_called_once_with()


async def test_a_failed_subscription_stops_those_already_started(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """When the Home subscription is refused, the device one started before it stops."""
    subscriptions = mock_client.subscriptions
    subscriptions.subscribe_home.side_effect = SubscriptionError("refused")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    subscriptions.subscribe_device.return_value.assert_awaited_once_with()


async def test_account_updates_are_not_subscribed(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """Account updates name no Home or Lock, so nothing subscribes to them.

    On a real account, sharing changes came only as Home updates
    (tests/fixtures/live_sharing_events.json).
    """
    mock_client.subscriptions.subscribe_user.assert_not_called()


@pytest.mark.parametrize(
    ("operation", "count"), [("ShareHome", "6"), ("DeleteShare", "4")]
)
async def test_sharing_change_updates_the_count_without_a_poll(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
    operation: str,
    count: str,
) -> None:
    """Sharing the Home, or unsharing it, shows in the Shared user count at once.

    With the updates a real account got for an invite and a removal. The cloud then
    lists one more, or one fewer, than homes_sharedusers.json's five.
    """
    users = load_models(SharedUser, "homes_sharedusers.json")
    mock_client.homes.list_shared_users.return_value = (
        [*users, dataclasses.replace(users[0], email="user8@example.com")]
        if operation == "ShareHome"
        else users[1:]
    )
    mock_client.homes.get_devices.reset_mock()
    assert shared_users(hass) == "5"

    live_updates.push_home(recorded_home_event(operation))
    await hass.async_block_till_done()

    assert shared_users(hass) == count
    mock_client.homes.get_devices.assert_not_called()


async def test_another_homes_sharing_change_is_ignored(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """The Home subscription covers every Home; another Home's change reads nothing."""
    mock_client.homes.list_shared_users.reset_mock()

    live_updates.push_home(recorded_home_event("ShareHome", homeid="home-0002"))
    await hass.async_block_till_done()

    mock_client.homes.list_shared_users.assert_not_called()
    assert shared_users(hass) == "5"


async def test_unnamed_change_reads_the_shared_users(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """A sharing change that names no Home may be this one's, so it reads the list again.

    The cloud now lists one fewer than homes_sharedusers.json's five.
    """
    users = load_models(SharedUser, "homes_sharedusers.json")
    mock_client.homes.list_shared_users.return_value = users[1:]

    live_updates.push_home(recorded_home_event("DeleteShare", homeid=None))
    await hass.async_block_till_done()

    assert shared_users(hass) == "4"


async def test_a_burst_of_sharing_changes_reads_twice(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """The first change reads at once; the rest of a burst read once, after a pause."""
    users = load_models(SharedUser, "homes_sharedusers.json")
    mock_client.homes.list_shared_users.reset_mock()
    mock_client.homes.list_shared_users.return_value = users[1:]

    for operation in ("ShareHome", "DeleteShare", "ShareHome"):
        live_updates.push_home(recorded_home_event(operation))
    await hass.async_block_till_done()
    assert mock_client.homes.list_shared_users.await_count == 1
    assert shared_users(hass) == "4"

    mock_client.homes.list_shared_users.return_value = users[2:]
    await _advance(hass, freezer, timedelta(seconds=SHARED_USERS_COOLDOWN))

    assert mock_client.homes.list_shared_users.await_count == 2
    assert shared_users(hass) == "3"


@pytest.mark.parametrize(
    ("error", "reauth"),
    [
        (ApiError(500, None, "error"), 0),
        (KwiksetConnectionError("down"), 0),
        (ReauthRequiredError("refused"), 1),
    ],
)
async def test_failed_shared_users_read_keeps_the_count(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
    error: Exception,
    reauth: int,
) -> None:
    """A read after a live change that fails keeps the last count; refused starts reauth."""
    mock_client.homes.list_shared_users.side_effect = error

    live_updates.push_home(recorded_home_event("ShareHome"))
    await hass.async_block_till_done()

    assert shared_users(hass) == "5"
    assert reauth_flows(hass, init_integration) == reauth
