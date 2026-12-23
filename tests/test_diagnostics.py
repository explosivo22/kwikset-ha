"""Tests for the config entry diagnostics."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.core import HomeAssistant

from .common import MOCK_DEVICE_ID, MOCK_EMAIL, MOCK_HOME_ID, MOCK_TOKENS

pytestmark = pytest.mark.usefixtures("mock_setup_library")


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Diagnostics hold the entry and the cloud's payloads, with personal data redacted."""
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    assert diagnostics == snapshot
    text = str(diagnostics)
    for secret in (
        MOCK_EMAIL,
        MOCK_HOME_ID,
        MOCK_DEVICE_ID,
        MOCK_TOKENS.refresh_token,
        "SERIAL000001",
        "Name7",
        "First1",
        "+12015550101",
        "user3@example.com",
    ):
        assert secret not in text
