"""Tests for the Refresh lock status button of a Lock."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from aiokwikset import (
    ApiError,
    CommandFailedError,
    KwiksetConnectionError,
    ReauthRequiredError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from custom_components.kwikset.const import DOMAIN
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.const import ATTR_ENTITY_ID, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .common import MOCK_DEVICE_ID, reauth_flows

REFRESH = "button.lock_1_refresh_lock_status"

pytestmark = pytest.mark.usefixtures("mock_setup_library")


@pytest.fixture(autouse=True)
def only_button_platform() -> Generator[None]:
    """Set up only the button platform, so snapshots hold only its entities."""
    with patch("custom_components.kwikset.PLATFORMS", [Platform.BUTTON]):
        yield


async def _press(hass: HomeAssistant) -> None:
    """Press the refresh button and wait for it."""
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: REFRESH}, blocking=True
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """The refresh button, which starts disabled."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.usefixtures("init_integration")
async def test_disabled_by_default(entity_registry: er.EntityRegistry) -> None:
    """The button is ``{device_id}_refresh_lock_status`` and starts disabled."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.BUTTON, DOMAIN, f"{MOCK_DEVICE_ID}_refresh_lock_status"
    )
    assert entity_id is not None
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_press(hass: HomeAssistant, mock_client: AsyncMock) -> None:
    """A press asks the Lock to report its Lock status; the answer comes live."""
    mock_client.commands.request_proof_of_status.return_value = True

    await _press(hass)

    mock_client.commands.request_proof_of_status.assert_awaited_once_with(
        MOCK_DEVICE_ID
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_skipped_press(hass: HomeAssistant, mock_client: AsyncMock) -> None:
    """A press inside the library's 15 minutes sends nothing, and says so."""
    mock_client.commands.request_proof_of_status.return_value = False

    with pytest.raises(ServiceValidationError) as raised:
        await _press(hass)

    assert raised.value.translation_key == "lock_status_refresh_skipped"
    assert raised.value.translation_placeholders == {"minutes": "15"}


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (
            CommandFailedError(
                MOCK_DEVICE_ID, "request_proof_of_status", "Lock is offline"
            ),
            "command_failed",
        ),
        (KwiksetConnectionError("down"), "cannot_connect"),
        (ApiError(500, None, "error"), "api_error"),
        (ReauthRequiredError("refused"), "reauth_required"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_refused_press(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    error: Exception,
    key: str,
) -> None:
    """A refused request raises a translated error; refused tokens start reauth."""
    mock_client.commands.request_proof_of_status.side_effect = error

    with pytest.raises(HomeAssistantError) as raised:
        await _press(hass)

    assert raised.value.translation_key == key
    assert reauth_flows(hass, init_integration) == (
        1 if key == "reauth_required" else 0
    )
