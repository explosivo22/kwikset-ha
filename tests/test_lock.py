"""Tests for the lock entity: state, commands and the optimistic confirmation."""

import asyncio
from collections.abc import Generator
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from aiokwikset import (
    ApiError,
    CommandFailedError,
    KwiksetConnectionError,
    ReauthRequiredError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.kwikset.lock import CONFIRM_TIMEOUT
from homeassistant.components.lock import (
    DOMAIN as LOCK_DOMAIN,
    SERVICE_LOCK,
    SERVICE_UNLOCK,
    LockState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from .common import MOCK_DEVICE_ID, LiveUpdates, device_event, reauth_flows

LOCK_ENTITY = "lock.lock_1"

pytestmark = pytest.mark.usefixtures("mock_setup_library")


@pytest.fixture(autouse=True)
def only_lock_platform() -> Generator[None]:
    """Set up only the lock platform, so snapshots hold only its entities."""
    with patch("custom_components.kwikset.PLATFORMS", [Platform.LOCK]):
        yield


def _state(hass: HomeAssistant) -> str:
    """Return the lock entity's state."""
    state = hass.states.get(LOCK_ENTITY)
    assert state is not None
    return state.state


async def _call(hass: HomeAssistant, service: str) -> None:
    """Call a lock action on the lock entity and wait for it."""
    await hass.services.async_call(
        LOCK_DOMAIN, service, {ATTR_ENTITY_ID: LOCK_ENTITY}, blocking=True
    )


async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """The lock entity, with 0.8's unique ID ``{device_id}_lock``."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)
    entry = entity_registry.async_get(LOCK_ENTITY)
    assert entry is not None
    assert entry.unique_id == f"{MOCK_DEVICE_ID}_lock"


@pytest.mark.parametrize(
    ("lock_status", "state"),
    [
        ("Jammed", LockState.JAMMED),
        ("Unknown", STATE_UNKNOWN),
        ("Unlocked", LockState.UNLOCKED),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_lock_status(
    hass: HomeAssistant, live_updates: LiveUpdates, lock_status: str, state: str
) -> None:
    """Each Lock status shows as the entity's state."""
    live_updates.push(device_event(devicestatus=lock_status))
    await hass.async_block_till_done()

    assert _state(hass) == state


@pytest.mark.usefixtures("init_integration")
async def test_unlock_then_confirmed(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """Unlocking shows unlocked at once; other updates keep it until one confirms."""
    await _call(hass, SERVICE_UNLOCK)

    mock_client.commands.unlock.assert_awaited_once_with(MOCK_DEVICE_ID)
    assert _state(hass) == LockState.UNLOCKED

    # A live update that doesn't carry the new Lock status yet doesn't undo it
    live_updates.push(device_event(batterypercentage=44))
    await hass.async_block_till_done()
    assert _state(hass) == LockState.UNLOCKED

    live_updates.push(device_event(devicestatus="Unlocked"))
    await hass.async_block_till_done()
    assert _state(hass) == LockState.UNLOCKED

    # Once confirmed, the Lock's own reports show again
    live_updates.push(device_event(devicestatus="Locked"))
    await hass.async_block_till_done()
    assert _state(hass) == LockState.LOCKED


@pytest.mark.usefixtures("init_integration")
async def test_lock_command(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """Locking sends the lock command and shows locked."""
    live_updates.push(device_event(devicestatus="Unlocked"))
    await hass.async_block_till_done()

    await _call(hass, SERVICE_LOCK)

    mock_client.commands.lock.assert_awaited_once_with(MOCK_DEVICE_ID)
    assert _state(hass) == LockState.LOCKED


@pytest.mark.usefixtures("init_integration")
async def test_jammed_ends_the_wait(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """A jam reported after a command shows at once."""
    await _call(hass, SERVICE_UNLOCK)

    live_updates.push(device_event(devicestatus="Jammed"))
    await hass.async_block_till_done()

    assert _state(hass) == LockState.JAMMED


async def test_unconfirmed_command_refreshes_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """With no confirmation in 30 seconds the Home is read once, and its report shows."""
    await _call(hass, SERVICE_UNLOCK)
    assert _state(hass) == LockState.UNLOCKED

    freezer.tick(timedelta(seconds=CONFIRM_TIMEOUT - 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_client.homes.get_devices.await_count == 1
    assert _state(hass) == LockState.UNLOCKED

    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.homes.get_devices.await_count == 2
    # The cloud still reports the fixture's Locked
    assert _state(hass) == LockState.LOCKED


async def test_second_command_restarts_the_wait(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """A second command waits its own 30 seconds; the first one's wait is dropped."""
    await _call(hass, SERVICE_UNLOCK)
    freezer.tick(timedelta(seconds=CONFIRM_TIMEOUT - 5))
    async_fire_time_changed(hass)
    await _call(hass, SERVICE_LOCK)

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_client.homes.get_devices.assert_awaited_once()
    assert _state(hass) == LockState.LOCKED


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (
            CommandFailedError(MOCK_DEVICE_ID, "unlock", "Lock is offline"),
            "command_failed",
        ),
        (KwiksetConnectionError("down"), "cannot_connect"),
        (ApiError(500, None, "error"), "api_error"),
        (ReauthRequiredError("refused"), "reauth_required"),
    ],
)
async def test_refused_command(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    error: Exception,
    key: str,
) -> None:
    """A refused command raises a translated error and leaves the state as it was.

    Refused tokens also start reauth.
    """
    mock_client.commands.unlock.side_effect = error

    with pytest.raises(HomeAssistantError) as raised:
        await _call(hass, SERVICE_UNLOCK)

    assert raised.value.translation_key == key
    assert _state(hass) == LockState.LOCKED
    assert reauth_flows(hass, init_integration) == (
        1 if key == "reauth_required" else 0
    )


async def test_command_failed_carries_the_reason(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """The cloud's reason for refusing a command is in the error shown."""
    mock_client.commands.lock.side_effect = CommandFailedError(
        MOCK_DEVICE_ID, "lock", "Lock is offline"
    )

    with pytest.raises(HomeAssistantError) as raised:
        await _call(hass, SERVICE_LOCK)

    assert raised.value.translation_placeholders == {"reason": "Lock is offline"}


async def test_unload_while_waiting(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """Unloading during the wait drops it: nothing reads the Home afterwards."""
    await _call(hass, SERVICE_UNLOCK)

    await hass.config_entries.async_unload(init_integration.entry_id)
    freezer.tick(timedelta(seconds=CONFIRM_TIMEOUT + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_client.homes.get_devices.assert_awaited_once()


async def _hold_second_read(mock_client: AsyncMock) -> asyncio.Event:
    """Make the next read of the Home wait until the returned event is set."""
    release = asyncio.Event()
    devices = mock_client.homes.get_devices.return_value

    async def _held(home_id: str) -> object:
        await release.wait()
        return devices

    mock_client.homes.get_devices.side_effect = _held
    return release


async def test_unload_during_the_read_cancels_it(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """The read after an unconfirmed command is the entry's work: unloading ends it."""
    await _call(hass, SERVICE_UNLOCK)
    await _hold_second_read(mock_client)
    freezer.tick(timedelta(seconds=CONFIRM_TIMEOUT + 1))
    async_fire_time_changed(hass)
    await asyncio.sleep(0)
    assert mock_client.homes.get_devices.await_count == 2

    await hass.config_entries.async_unload(init_integration.entry_id)
    # Nothing is left running that would keep this waiting
    await hass.async_block_till_done()


async def test_command_during_the_read_keeps_its_own_wait(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """A command sent while the read is out shows its Lock status, not the read's."""
    await _call(hass, SERVICE_UNLOCK)
    release = await _hold_second_read(mock_client)
    freezer.tick(timedelta(seconds=CONFIRM_TIMEOUT + 1))
    async_fire_time_changed(hass)
    await asyncio.sleep(0)

    await _call(hass, SERVICE_UNLOCK)
    release.set()
    await hass.async_block_till_done()

    # The cloud still reports the fixture's Locked; the unlock waits for its confirmation
    assert _state(hass) == LockState.UNLOCKED


@pytest.mark.usefixtures("init_integration")
async def test_command_writes_no_stale_state(hass: HomeAssistant) -> None:
    """An unlock goes unlocking, then unlocked, never back through locked."""
    states: list[str] = []

    @callback
    def _record(event: Event[EventStateChangedData]) -> None:
        if (new := event.data["new_state"]) is not None:
            states.append(new.state)

    async_track_state_change_event(hass, LOCK_ENTITY, _record)
    await _call(hass, SERVICE_UNLOCK)

    assert states == [LockState.UNLOCKING, LockState.UNLOCKED]


async def test_confirmed_during_command_does_not_wait(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """A live update that confirms while the command is out ends the wait at once.

    A later Lock status then shows straight away, and no refresh follows.
    """

    async def _unlock(device_id: str) -> None:
        live_updates.push(device_event(device_id, devicestatus="Unlocked"))

    mock_client.commands.unlock.side_effect = _unlock
    await _call(hass, SERVICE_UNLOCK)

    live_updates.push(device_event(devicestatus="Locked"))
    await hass.async_block_till_done()
    assert _state(hass) == LockState.LOCKED

    freezer.tick(timedelta(seconds=CONFIRM_TIMEOUT + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    mock_client.homes.get_devices.assert_awaited_once()


@pytest.mark.usefixtures("init_integration")
async def test_offline_lock_is_unavailable(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """A Lock the cloud reports offline shows unavailable, not its last Lock status."""
    live_updates.push(device_event(connectivitystatus="disconnected"))
    await hass.async_block_till_done()
    assert _state(hass) == STATE_UNAVAILABLE

    live_updates.push(device_event(connectivitystatus="connected"))
    await hass.async_block_till_done()
    assert _state(hass) == LockState.LOCKED
