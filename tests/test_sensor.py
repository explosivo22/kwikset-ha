"""Tests for the sensors of a Lock and of the Home."""

from collections.abc import Generator
import dataclasses
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from aiokwikset import ApiError, HistoryPage
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.kwikset.const import DOMAIN
from custom_components.kwikset.coordinator import HISTORY_COOLDOWN
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .common import MOCK_DEVICE_ID, MOCK_HOME_ID, LiveUpdates, device_event

BATTERY = "sensor.lock_1_battery"
LAST_LOCK_EVENT = "sensor.lock_1_last_lock_event"
SHARED_USERS = "sensor.home_1_shared_users"
ACCESS_CODES = "sensor.lock_1_access_codes"

pytestmark = pytest.mark.usefixtures("mock_setup_library")


@pytest.fixture(autouse=True)
def only_sensor_platform() -> Generator[None]:
    """Set up only the sensor platform, so snapshots hold only its entities."""
    with patch("custom_components.kwikset.PLATFORMS", [Platform.SENSOR]):
        yield


def _state(hass: HomeAssistant, entity_id: str) -> str:
    """Return an entity's state."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Every sensor, the disabled-by-default ones included."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.parametrize(
    ("key", "enabled"),
    [
        ("battery", True),
        ("last_lock_event", True),
        ("last_lock_user", False),
        ("last_lock_method", False),
        ("last_lock_category", False),
        ("access_code_count", True),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_lock_sensor_ids(
    entity_registry: er.EntityRegistry, key: str, enabled: bool
) -> None:
    """Each Lock sensor keeps 0.8's unique ID ``{device_id}_{key}``, and its default."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{MOCK_DEVICE_ID}_{key}"
    )
    assert entity_id is not None
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert (entry.disabled_by is None) is enabled


@pytest.mark.usefixtures("init_integration")
async def test_shared_user_count(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The Home's sensor keeps 0.8's ``{home_id}_home_user_count``, on a Home device.

    homes_sharedusers.json lists five Shared users.
    """
    entry = entity_registry.async_get(SHARED_USERS)
    assert entry is not None
    assert entry.unique_id == f"{MOCK_HOME_ID}_home_user_count"
    assert entry.device_id is not None
    device = device_registry.async_get(entry.device_id)
    assert device is not None
    assert device.identifiers == {(DOMAIN, MOCK_HOME_ID)}
    assert _state(hass, SHARED_USERS) == "5"


async def test_shared_users_unreadable(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """Shared users the cloud won't list leave the count unknown; the rest loads."""
    mock_client.homes.list_shared_users.side_effect = ApiError(403, None, "forbidden")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _state(hass, SHARED_USERS) == STATE_UNKNOWN
    assert _state(hass, BATTERY) == "45"


async def test_shared_users_kept_when_a_read_fails(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """A poll that can't read the Shared users keeps the count it had."""
    mock_client.homes.list_shared_users.side_effect = ApiError(500, None, "error")

    freezer.tick(timedelta(minutes=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.homes.list_shared_users.await_count == 2
    assert _state(hass, SHARED_USERS) == "5"


@pytest.mark.usefixtures("init_integration")
async def test_battery_from_live_update(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """The battery follows live updates, with no poll."""
    assert _state(hass, BATTERY) == "45"

    live_updates.push(device_event(batterypercentage=12))
    await hass.async_block_till_done()

    assert _state(hass, BATTERY) == "12"


@pytest.mark.usefixtures("init_integration")
async def test_last_lock_event(hass: HomeAssistant) -> None:
    """The latest history event shows as 0.8 showed it, with its details.

    history_v4.json's latest event: Name7 locked it from the app.
    """
    state = hass.states.get(LAST_LOCK_EVENT)
    assert state is not None
    assert state.state == "Locked by Name7 via Mobile ( WiFi, LTE, ETC)"
    assert state.attributes["user"] == "Name7"
    assert state.attributes["timestamp"] == 1797408437
    assert state.attributes["event_category"] == "Lock Mechanism"
    assert state.attributes["total_events"] == 20


@pytest.mark.parametrize(
    ("user", "event_type", "state"),
    [
        (None, "Keypad", "Locked"),
        ("Name7", None, "Locked by Name7"),
    ],
)
async def test_last_lock_event_without_details(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    user: str | None,
    event_type: str | None,
    state: str,
) -> None:
    """An event without a user or method shows what it has."""
    page: HistoryPage = mock_client.history.get.return_value
    latest = dataclasses.replace(page.events[0], user=user, event_type=event_type)
    mock_client.history.get.return_value = dataclasses.replace(
        page, events=[latest, *page.events[1:]]
    )
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _state(hass, LAST_LOCK_EVENT) == state


async def test_no_history(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """With no history to read, the last lock event is unknown."""
    mock_client.history.get.side_effect = ApiError(500, None, "error")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(LAST_LOCK_EVENT)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes["total_events"] == 0


async def test_last_lock_event_follows_live_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """A live Lock status change reads the history again, which the sensor shows."""
    page: HistoryPage = mock_client.history.get.return_value
    unlocked = dataclasses.replace(
        page.events[0], event="Unlocked", user=None, event_type="Keypad"
    )
    mock_client.history.get.return_value = dataclasses.replace(
        page, events=[unlocked, *page.events]
    )

    live_updates.push(device_event(devicestatus="Unlocked"))
    freezer.tick(timedelta(seconds=HISTORY_COOLDOWN + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert _state(hass, LAST_LOCK_EVENT) == "Unlocked"


async def test_access_code_count_counts_a_code_found_from_the_app(
    hass: HomeAssistant, init_integration: MockConfigEntry, live_updates: LiveUpdates
) -> None:
    """A code the app created shows up through the lock's sync event (source device)."""
    state = hass.states.get(ACCESS_CODES)
    assert state is not None
    assert state.state == "0"
    assert state.attributes["occupied_slots"] == []

    # Characters 4-5 of the CRC are the Slot in hex: 0x07
    live_updates.push(
        device_event(operationtype="SyncAccessCode", accesscodebyindex="ab1207ffee")
    )
    await hass.async_block_till_done()

    state = hass.states.get(ACCESS_CODES)
    assert state is not None
    assert state.state == "1"
    assert state.attributes["occupied_slots"] == [7]
    assert state.attributes["access_codes"] == [
        {
            "slot": 7,
            "name": "",
            "source": "device",
            "enabled": True,
            "schedule_type": "unknown",
        }
    ]

    # The same report again records nothing new
    live_updates.push(
        device_event(operationtype="SyncAccessCode", accesscodebyindex="ab1207ffee")
    )
    await hass.async_block_till_done()
    assert _state(hass, ACCESS_CODES) == "1"


@pytest.mark.parametrize(
    "wire",
    [
        {"issyncsuccess": "false", "failurereason": "TIMEOUT"},
        # The Lock's answer to a delete (status 19)
        {"lockmqresponse": "REDACTED-TOKEN-1,030107,19"},
    ],
    ids=["failed_sync", "delete_report"],
)
async def test_access_code_not_found_from_a_failed_or_delete_sync(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    live_updates: LiveUpdates,
    wire: dict[str, str],
) -> None:
    """A sync that failed, or that reports a delete, records no code."""
    live_updates.push(
        device_event(
            operationtype="SyncAccessCode", accesscodebyindex="ab1207ff", **wire
        )
    )
    await hass.async_block_till_done()
    assert _state(hass, ACCESS_CODES) == "0"


async def test_access_code_found_for_another_home_is_ignored(
    hass: HomeAssistant, init_integration: MockConfigEntry, live_updates: LiveUpdates
) -> None:
    """A sync event for a Lock outside this Home records nothing."""
    live_updates.push(
        device_event(
            "other-device", operationtype="SyncAccessCode", accesscodebyindex="ab1207"
        )
    )
    await hass.async_block_till_done()
    assert _state(hass, ACCESS_CODES) == "0"
