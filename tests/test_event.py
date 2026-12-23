"""Tests for the lock event entity: events fired from history and live updates."""

from collections.abc import Callable, Generator
import dataclasses
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from aiokwikset import ApiError, HistoryEvent, HistoryPage
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.kwikset.coordinator import HISTORY_COOLDOWN
from homeassistant.components.event import ATTR_EVENT_TYPE
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .common import MOCK_DEVICE_ID, LiveUpdates, device_event

LOCK_EVENT = "event.lock_1_lock_event"

pytestmark = pytest.mark.usefixtures("mock_setup_library")


@pytest.fixture(autouse=True)
def only_event_platform() -> Generator[None]:
    """Set up only the event platform, so snapshots hold only its entities."""
    with patch("custom_components.kwikset.PLATFORMS", [Platform.EVENT]):
        yield


def _new_event(page: HistoryPage, event: str, *, seconds: int = 60) -> HistoryPage:
    """Return ``page`` with a newer event on top, ``seconds`` after the latest."""
    latest = page.events[0]
    assert latest.timestamp is not None
    newer = dataclasses.replace(
        latest,
        event=event,
        user=None,
        event_type="Keypad",
        timestamp=latest.timestamp + timedelta(seconds=seconds),
    )
    return dataclasses.replace(page, events=[newer, *page.events])


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Run the 15-minute poll."""
    freezer.tick(timedelta(minutes=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """The lock event entity, with 0.8's unique ID; history at setup fires nothing."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)
    entry = entity_registry.async_get(LOCK_EVENT)
    assert entry is not None
    assert entry.unique_id == f"{MOCK_DEVICE_ID}_lock_event"
    state = hass.states.get(LOCK_EVENT)
    assert state is not None
    assert state.state == STATE_UNKNOWN


async def test_event_from_live_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
) -> None:
    """An unlock at the keypad, delivered live, fires ``unlocked`` with no poll."""
    mock_client.history.get.return_value = _new_event(
        mock_client.history.get.return_value, "Unlocked"
    )

    live_updates.push(device_event(devicestatus="Unlocked"))
    freezer.tick(timedelta(seconds=HISTORY_COOLDOWN + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.homes.get_devices.await_count == 1
    state = hass.states.get(LOCK_EVENT)
    assert state is not None
    assert state.state == dt_util.utcnow().isoformat(timespec="milliseconds")
    assert state.attributes[ATTR_EVENT_TYPE] == "unlocked"
    assert state.attributes["method"] == "Keypad"
    assert state.attributes["user"] is None
    assert state.attributes["device_name"] == "Lock 1"
    assert state.attributes["timestamp"] == 1797408437 + 60


@pytest.mark.parametrize("event", ["Locked", "Unlocked", "Jammed"])
async def test_event_from_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    event: str,
) -> None:
    """A new event found by a poll fires its event type."""
    mock_client.history.get.return_value = _new_event(
        mock_client.history.get.return_value, event
    )

    await _poll(hass, freezer)

    state = hass.states.get(LOCK_EVENT)
    assert state is not None
    assert state.attributes[ATTR_EVENT_TYPE] == event.lower()


@pytest.mark.parametrize(
    "page",
    [
        # The same history again
        lambda page: page,
        # An event the entity has no type for
        lambda page: _new_event(page, "Access code added"),
        # An older event on top: a stale copy of the history
        lambda page: dataclasses.replace(page, events=page.events[1:]),
    ],
    ids=["unchanged", "other_event", "older"],
)
async def test_no_event(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    page: Callable[[HistoryPage], HistoryPage],
) -> None:
    """A poll with nothing new to report fires nothing."""
    mock_client.history.get.return_value = page(mock_client.history.get.return_value)

    await _poll(hass, freezer)

    state = hass.states.get(LOCK_EVENT)
    assert state is not None
    assert state.state == STATE_UNKNOWN


async def test_first_history_fires_nothing(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """History first read after setup marks the start: only later events fire."""
    page: HistoryPage = mock_client.history.get.return_value
    mock_client.history.get.side_effect = ApiError(500, None, "error")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_client.history.get.side_effect = None
    await _poll(hass, freezer)
    state = hass.states.get(LOCK_EVENT)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    mock_client.history.get.return_value = _new_event(page, "Locked")
    await _poll(hass, freezer)
    state = hass.states.get(LOCK_EVENT)
    assert state is not None
    assert state.attributes[ATTR_EVENT_TYPE] == "locked"


async def test_event_after_empty_history(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """A Lock with no history yet fires its first event, untimed or not."""
    page: HistoryPage = mock_client.history.get.return_value
    mock_client.history.get.return_value = dataclasses.replace(page, events=[])
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    untimed = HistoryEvent(event="Locked", device_name="Lock 1")
    mock_client.history.get.return_value = dataclasses.replace(page, events=[untimed])
    await _poll(hass, freezer)

    state = hass.states.get(LOCK_EVENT)
    assert state is not None
    assert state.attributes[ATTR_EVENT_TYPE] == "locked"
    assert state.attributes["timestamp"] is None


async def test_stale_history_does_not_fire_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """A stale history between two current ones fires nothing, then or after."""
    page: HistoryPage = mock_client.history.get.return_value
    fired: list[str] = []

    @callback
    def _record(event: Event[EventStateChangedData]) -> None:
        if (new := event.data["new_state"]) is not None:
            fired.append(new.attributes[ATTR_EVENT_TYPE])

    async_track_state_change_event(hass, LOCK_EVENT, _record)
    mock_client.history.get.return_value = dataclasses.replace(
        page, events=page.events[1:]
    )
    await _poll(hass, freezer)
    mock_client.history.get.return_value = page
    await _poll(hass, freezer)

    assert fired == []


async def test_each_new_event_fires_in_order(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """Two events in one history read both fire, the older one first."""
    fired: list[str] = []

    @callback
    def _record(event: Event[EventStateChangedData]) -> None:
        if (new := event.data["new_state"]) is not None:
            fired.append(new.attributes[ATTR_EVENT_TYPE])

    async_track_state_change_event(hass, LOCK_EVENT, _record)
    page = _new_event(mock_client.history.get.return_value, "Unlocked")
    mock_client.history.get.return_value = _new_event(page, "Locked")

    await _poll(hass, freezer)

    assert fired == ["unlocked", "locked"]
