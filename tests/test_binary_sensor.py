"""Tests for the binary sensors of a Lock."""

from collections.abc import Generator
import dataclasses
from unittest.mock import AsyncMock, patch

from aiokwikset import HomeDevices
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import MOCK_DEVICE_ID, LiveUpdates, device_event

CONNECTIVITY_ENTITY = "binary_sensor.lock_1_connectivity"

pytestmark = pytest.mark.usefixtures("mock_setup_library")


@pytest.fixture(autouse=True)
def only_binary_sensor_platform() -> Generator[None]:
    """Set up only the binary sensor platform, so snapshots hold only its entities."""
    with patch("custom_components.kwikset.PLATFORMS", [Platform.BINARY_SENSOR]):
        yield


def _state(hass: HomeAssistant) -> str:
    """Return the connectivity sensor's state."""
    state = hass.states.get(CONNECTIVITY_ENTITY)
    assert state is not None
    return state.state


async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """The connectivity sensor, with 0.8's unique ID ``{device_id}_connectivity``."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)
    entry = entity_registry.async_get(CONNECTIVITY_ENTITY)
    assert entry is not None
    assert entry.unique_id == f"{MOCK_DEVICE_ID}_connectivity"


@pytest.mark.parametrize(
    ("connectivity", "state"),
    [
        ("disconnected", STATE_OFF),
        ("Online", STATE_ON),
        ("connected", STATE_ON),
        ("something-new", STATE_UNKNOWN),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_connectivity_from_live_update(
    hass: HomeAssistant, live_updates: LiveUpdates, connectivity: str, state: str
) -> None:
    """Connectivity follows the cloud's text in live updates, and stays available.

    The sensor reports the connection, so an offline Lock reads off, not unavailable.
    """
    live_updates.push(device_event(connectivitystatus="offline"))
    await hass.async_block_till_done()
    assert _state(hass) == STATE_OFF

    live_updates.push(device_event(connectivitystatus=connectivity))
    await hass.async_block_till_done()

    assert _state(hass) == state


async def test_connectivity_unknown(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """A Lock whose connectivity the cloud leaves out reads as unknown, not offline."""
    home: HomeDevices = mock_client.homes.get_devices.return_value
    mock_client.homes.get_devices.return_value = dataclasses.replace(
        home, locks=[dataclasses.replace(home.locks[0], connectivity=None)]
    )
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _state(hass) == STATE_UNKNOWN
