"""Tests for the setting switches of a Lock."""

from collections.abc import Generator
import dataclasses
from unittest.mock import AsyncMock, patch

from aiokwikset import (
    ApiError,
    CommandFailedError,
    HomeDevices,
    KwiksetConnectionError,
    ReauthRequiredError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from custom_components.kwikset.const import DOMAIN
from homeassistant.components.switch import (
    DOMAIN as SWITCH_DOMAIN,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .common import MOCK_DEVICE_ID, LiveUpdates, device_event, reauth_flows

LED = "switch.lock_1_led"
AUTOLOCK = "switch.lock_1_auto_lock"

pytestmark = pytest.mark.usefixtures("mock_setup_library")


@pytest.fixture(autouse=True)
def only_switch_platform() -> Generator[None]:
    """Set up only the switch platform, so snapshots hold only its entities."""
    with patch("custom_components.kwikset.PLATFORMS", [Platform.SWITCH]):
        yield


def _state(hass: HomeAssistant, entity_id: str) -> str:
    """Return an entity's state."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def _call(hass: HomeAssistant, service: str, entity_id: str) -> None:
    """Call a switch action on one switch and wait for it."""
    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Every switch, the disabled-by-default one included."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.parametrize(
    ("key", "enabled"),
    [
        ("led_switch", True),
        ("audio_switch", True),
        ("secure_screen_switch", False),
        ("autolock_switch", True),
        ("secure_mode_switch", True),
        ("double_tap_switch", False),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_switch_ids(
    entity_registry: er.EntityRegistry, key: str, enabled: bool
) -> None:
    """Each switch keeps 0.8's unique ID ``{device_id}_{key}``, and its default."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.SWITCH, DOMAIN, f"{MOCK_DEVICE_ID}_{key}"
    )
    assert entity_id is not None
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert (entry.disabled_by is None) is enabled


@pytest.mark.parametrize(
    ("entity_id", "service", "command", "on"),
    [
        ("switch.lock_1_led", SERVICE_TURN_OFF, "set_led", False),
        ("switch.lock_1_audio", SERVICE_TURN_OFF, "set_audio", False),
        ("switch.lock_1_secure_screen", SERVICE_TURN_ON, "set_secure_screen", True),
        ("switch.lock_1_secure_mode", SERVICE_TURN_ON, "set_secure_mode", True),
        ("switch.lock_1_double_tap", SERVICE_TURN_ON, "set_double_tap", True),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_command(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    entity_id: str,
    service: str,
    command: str,
    on: bool,
) -> None:
    """Each switch sends its setting by device ID, and shows it at once."""
    await _call(hass, service, entity_id)

    getattr(mock_client.commands, command).assert_awaited_once_with(MOCK_DEVICE_ID, on)
    assert _state(hass, entity_id) == (STATE_ON if on else STATE_OFF)


@pytest.mark.parametrize(
    ("entity_id", "wire"),
    [
        # The fixture's Lock reports secure mode "Disabled" and no double-tap key
        ("switch.lock_1_secure_mode", {"securemodeenabled": "Enabled"}),
        ("switch.lock_1_double_tap", {"doubletapstatus": "true"}),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_new_setting_from_live_update(
    hass: HomeAssistant, live_updates: LiveUpdates, entity_id: str, wire: dict[str, str]
) -> None:
    """Secure mode and double-tap read off until a live update turns them on."""
    assert _state(hass, entity_id) == STATE_OFF

    live_updates.push(device_event(**wire))
    await hass.async_block_till_done()

    assert _state(hass, entity_id) == STATE_ON


@pytest.mark.usefixtures("init_integration")
async def test_shown_setting_kept_until_reported(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """A live update without the setting keeps the new one; one with it replaces it."""
    await _call(hass, SERVICE_TURN_OFF, LED)

    live_updates.push(device_event(batterypercentage=40))
    await hass.async_block_till_done()
    assert _state(hass, LED) == STATE_OFF

    live_updates.push(device_event(ledstatus="true"))
    await hass.async_block_till_done()
    assert _state(hass, LED) == STATE_ON


@pytest.mark.usefixtures("init_integration")
async def test_autolock_off_keeps_the_delay(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """Turning auto-lock off sends the Lock's delay, as the app does."""
    live_updates.push(device_event(autolockstate="true", autolockdelay=60))
    await hass.async_block_till_done()
    assert _state(hass, AUTOLOCK) == STATE_ON

    await _call(hass, SERVICE_TURN_OFF, AUTOLOCK)

    mock_client.commands.set_autolock.assert_awaited_once_with(
        MOCK_DEVICE_ID, False, 60
    )
    assert _state(hass, AUTOLOCK) == STATE_OFF


@pytest.mark.parametrize(
    ("delay", "sent"),
    [
        # The fixture's Lock reports 0 while auto-lock is off: the default applies
        (0, 30),
        (300, 300),
        # Set over BLE; the cloud refuses it with auto-lock on
        (45, 30),
    ],
)
async def test_autolock_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    delay: int,
    sent: int,
) -> None:
    """Turning auto-lock on keeps a delay the app offers, else takes the default.

    Turning it off again sends the delay it was turned on with. The delay comes from
    the device list: a live update leaves it out while auto-lock is off.
    """
    home: HomeDevices = mock_client.homes.get_devices.return_value
    mock_client.homes.get_devices.return_value = dataclasses.replace(
        home, locks=[dataclasses.replace(home.locks[0], autolock_delay=delay)]
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await _call(hass, SERVICE_TURN_ON, AUTOLOCK)

    mock_client.commands.set_autolock.assert_awaited_once_with(
        MOCK_DEVICE_ID, True, sent
    )
    assert _state(hass, AUTOLOCK) == STATE_ON

    await _call(hass, SERVICE_TURN_OFF, AUTOLOCK)
    mock_client.commands.set_autolock.assert_awaited_with(MOCK_DEVICE_ID, False, sent)


async def test_missing_setting_reads_off(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """A setting the cloud leaves out reads as off, not unknown."""
    home: HomeDevices = mock_client.homes.get_devices.return_value
    mock_client.homes.get_devices.return_value = dataclasses.replace(
        home, locks=[dataclasses.replace(home.locks[0], led_enabled=None)]
    )
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _state(hass, LED) == STATE_OFF


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (
            CommandFailedError(MOCK_DEVICE_ID, "set_led", "Lock is offline"),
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
    """A refused command raises a translated error and leaves the switch as it was.

    Refused tokens also start reauth.
    """
    mock_client.commands.set_led.side_effect = error

    with pytest.raises(HomeAssistantError) as raised:
        await _call(hass, SERVICE_TURN_OFF, LED)

    assert raised.value.translation_key == key
    assert _state(hass, LED) == STATE_ON
    assert reauth_flows(hass, init_integration) == (
        1 if key == "reauth_required" else 0
    )


@pytest.mark.usefixtures("init_integration")
async def test_live_update_during_a_command_is_kept(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """A live update that lands while a command is out isn't undone by its change.

    The switch shows only what it sent; the Lock status from the update stays.
    """

    async def _unlocked_meanwhile(device_id: str, on: bool) -> None:
        live_updates.push(device_event(devicestatus="Unlocked"))

    mock_client.commands.set_led.side_effect = _unlocked_meanwhile
    with patch("custom_components.kwikset.PLATFORMS", [Platform.SWITCH, Platform.LOCK]):
        await hass.config_entries.async_reload(
            hass.config_entries.async_entries(DOMAIN)[0].entry_id
        )
        await hass.async_block_till_done()
        await _call(hass, SERVICE_TURN_OFF, LED)

    assert _state(hass, LED) == STATE_OFF
    assert _state(hass, "lock.lock_1") == "unlocked"
