"""Tests for the setting selects of a Lock: auto-lock delay and keypad brightness."""

from collections.abc import Generator
import dataclasses
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiokwikset import (
    ApiError,
    Brightness,
    CommandFailedError,
    HomeDevices,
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

from custom_components.kwikset.const import DOMAIN, PICKER_DELAYS
from custom_components.kwikset.coordinator import CONNECTED_INTERVAL
from homeassistant.components.select import (
    ATTR_OPTION,
    ATTR_OPTIONS,
    DOMAIN as SELECT_DOMAIN,
    SERVICE_SELECT_OPTION,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.yaml import load_yaml_dict

from .common import MOCK_DEVICE_ID, LiveUpdates, device_event, reauth_flows

DELAY = "select.lock_1_auto_lock_delay"
BRIGHTNESS = "select.lock_1_keypad_brightness"

pytestmark = pytest.mark.usefixtures("mock_setup_library")


@pytest.fixture(autouse=True)
def only_select_platform() -> Generator[None]:
    """Set up only the select platform, so snapshots hold only its entities."""
    with patch("custom_components.kwikset.PLATFORMS", [Platform.SELECT]):
        yield


def _state(hass: HomeAssistant, entity_id: str) -> str:
    """Return an entity's state."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def _select(hass: HomeAssistant, entity_id: str, option: str) -> None:
    """Choose an option of one select and wait for it."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: option},
        blocking=True,
    )


async def _setup_with_autolock(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    *,
    enabled: bool,
    delay: int,
) -> None:
    """Set up a Home whose Lock reports auto-lock ``enabled`` with ``delay`` seconds."""
    home: HomeDevices = mock_client.homes.get_devices.return_value
    lock = dataclasses.replace(
        home.locks[0], autolock_enabled=enabled, autolock_delay=delay
    )
    mock_client.homes.get_devices.return_value = dataclasses.replace(home, locks=[lock])
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Both selects, the disabled-by-default one included."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.parametrize(
    ("key", "enabled"), [("autolock_delay", True), ("keypad_brightness", False)]
)
@pytest.mark.usefixtures("init_integration")
async def test_select_ids(
    entity_registry: er.EntityRegistry, key: str, enabled: bool
) -> None:
    """Each select is ``{device_id}_{key}``, with its default."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, f"{MOCK_DEVICE_ID}_{key}"
    )
    assert entity_id is not None
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert (entry.disabled_by is None) is enabled


@pytest.mark.usefixtures("init_integration")
async def test_delay_options(hass: HomeAssistant) -> None:
    """The delays are the app picker's, in seconds; no "unknown" option."""
    state = hass.states.get(DELAY)
    assert state is not None
    assert state.attributes[ATTR_OPTIONS] == [
        "15",
        "30",
        "60",
        "180",
        "300",
        "600",
        "1500",
    ]


@pytest.mark.parametrize(
    ("delay", "state"),
    [
        (300, "300"),
        # What the cloud reports while auto-lock is off
        (0, STATE_UNKNOWN),
        # Set over BLE; the picker doesn't offer it
        (45, STATE_UNKNOWN),
    ],
)
async def test_delay_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    delay: int,
    state: str,
) -> None:
    """The select shows the Lock's delay when the picker offers it, else unknown."""
    await _setup_with_autolock(
        hass, mock_config_entry, mock_client, enabled=True, delay=delay
    )

    assert _state(hass, DELAY) == state


@pytest.mark.parametrize("enabled", [True, False])
async def test_choose_delay(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    enabled: bool,
) -> None:
    """Choosing a delay sends it with auto-lock as it is, also while it's off.

    While off, the delay is stored for when auto-lock is turned on (open item 1).
    """
    await _setup_with_autolock(
        hass, mock_config_entry, mock_client, enabled=enabled, delay=30
    )

    await _select(hass, DELAY, "180")

    mock_client.commands.set_autolock.assert_awaited_once_with(
        MOCK_DEVICE_ID, enabled, 180
    )
    assert _state(hass, DELAY) == "180"


async def test_chosen_delay_turns_autolock_on_with_it(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """With auto-lock off, the delay chosen is the one the Auto-lock switch turns on with."""
    with patch(
        "custom_components.kwikset.PLATFORMS", [Platform.SELECT, Platform.SWITCH]
    ):
        await _setup_with_autolock(
            hass, mock_config_entry, mock_client, enabled=False, delay=0
        )
        await _select(hass, DELAY, "600")
        await hass.services.async_call(
            Platform.SWITCH,
            "turn_on",
            {ATTR_ENTITY_ID: "switch.lock_1_auto_lock"},
            blocking=True,
        )

    mock_client.commands.set_autolock.assert_awaited_with(MOCK_DEVICE_ID, True, 600)


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_brightness_from_live_update(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """The keypad brightness is unknown until the Lock reports one."""
    assert _state(hass, BRIGHTNESS) == STATE_UNKNOWN

    live_updates.push(device_event(brightness="2"))
    await hass.async_block_till_done()

    assert _state(hass, BRIGHTNESS) == "bright"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_choose_brightness(hass: HomeAssistant, mock_client: AsyncMock) -> None:
    """Choosing a brightness sends its level, and shows it at once."""
    state = hass.states.get(BRIGHTNESS)
    assert state is not None
    assert state.attributes[ATTR_OPTIONS] == ["dim", "normal", "bright"]

    await _select(hass, BRIGHTNESS, "dim")

    mock_client.commands.set_brightness.assert_awaited_once_with(
        MOCK_DEVICE_ID, Brightness.DIM
    )
    assert _state(hass, BRIGHTNESS) == "dim"


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (
            CommandFailedError(MOCK_DEVICE_ID, "set_autolock", "Lock is offline"),
            "command_failed",
        ),
        (KwiksetConnectionError("down"), "cannot_connect"),
        (ApiError(500, None, "error"), "api_error"),
        (ReauthRequiredError("refused"), "reauth_required"),
    ],
)
async def test_refused_command(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    error: Exception,
    key: str,
) -> None:
    """A refused command raises a translated error and leaves the select as it was.

    Refused tokens also start reauth.
    """
    await _setup_with_autolock(
        hass, mock_config_entry, mock_client, enabled=True, delay=30
    )
    mock_client.commands.set_autolock.side_effect = error

    with pytest.raises(HomeAssistantError) as raised:
        await _select(hass, DELAY, "60")

    assert raised.value.translation_key == key
    assert _state(hass, DELAY) == "30"
    assert reauth_flows(hass, mock_config_entry) == (
        1 if key == "reauth_required" else 0
    )


async def test_delay_refused_while_autolock_state_unknown(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """With auto-lock's state left out, choosing a delay sends nothing.

    Sending it as off could turn off an auto-lock that is on.
    """
    home: HomeDevices = mock_client.homes.get_devices.return_value
    lock = dataclasses.replace(home.locks[0], autolock_enabled=None, autolock_delay=30)
    mock_client.homes.get_devices.return_value = dataclasses.replace(home, locks=[lock])
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as raised:
        await _select(hass, DELAY, "60")

    assert raised.value.translation_key == "autolock_state_unknown"
    mock_client.commands.set_autolock.assert_not_awaited()
    assert _state(hass, DELAY) == "30"


def test_delay_options_agree_everywhere() -> None:
    """The picker's delays are written out for HA four times; each copy matches."""
    package = Path(__file__).parent.parent / "custom_components" / "kwikset"
    picker = [str(delay) for delay in PICKER_DELAYS]
    services = load_yaml_dict(package / "services.yaml")
    strings = json.loads((package / "strings.json").read_text(encoding="utf-8"))

    assert (
        services["set_autolock"]["fields"]["delay"]["selector"]["select"]["options"]
        == picker
    )
    assert list(strings["selector"]["autolock_delay"]["options"]) == picker
    assert list(strings["entity"]["select"]["autolock_delay"]["state"]) == picker


async def test_delay_while_off_as_a_real_lock_answers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A delay chosen with auto-lock off stays shown, and auto-lock turns on with it.

    As a real Lock answered (open item 1): a live update with auto-lock's state but no
    delay, then a device list that reports the delay sent.
    """
    with patch(
        "custom_components.kwikset.PLATFORMS", [Platform.SELECT, Platform.SWITCH]
    ):
        await _setup_with_autolock(
            hass, mock_config_entry, mock_client, enabled=False, delay=30
        )
        await _select(hass, DELAY, "180")

        live_updates.push(device_event(autolockstate="false"))
        await hass.async_block_till_done()
        assert _state(hass, DELAY) == "180"

        home: HomeDevices = mock_client.homes.get_devices.return_value
        mock_client.homes.get_devices.return_value = dataclasses.replace(
            home, locks=[dataclasses.replace(home.locks[0], autolock_delay=180)]
        )
        freezer.tick(CONNECTED_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert mock_client.homes.get_devices.await_count == 2
        assert _state(hass, DELAY) == "180"

        await hass.services.async_call(
            Platform.SWITCH,
            "turn_on",
            {ATTR_ENTITY_ID: "switch.lock_1_auto_lock"},
            blocking=True,
        )

    mock_client.commands.set_autolock.assert_awaited_with(MOCK_DEVICE_ID, True, 180)
