"""Tests for the config entry diagnostics."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from custom_components.kwikset.access_codes import STORAGE_KEY, STORAGE_VERSION
from homeassistant.core import HomeAssistant

from .common import MOCK_DEVICE_ID, MOCK_EMAIL, MOCK_HOME_ID, MOCK_TOKENS

pytestmark = pytest.mark.usefixtures("mock_setup_library")

PIN = "135790"
SYNC_TOKEN = "sync-token-0042"
CODE_NAME = "Dog walker"


@pytest.fixture
def stored_records(hass_storage: dict[str, Any]) -> None:
    """Store one Access code record for the Lock before setup reads the records."""
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            MOCK_DEVICE_ID: {
                "3": {
                    "slot": 3,
                    "name": CODE_NAME,
                    "code": PIN,
                    "schedule_type": "weekly",
                    "schedule": {
                        "start_hour": 9,
                        "start_minute": 0,
                        "end_hour": 17,
                        "end_minute": 0,
                        "days_of_week": 2,
                    },
                    "enabled": True,
                    "source": "ha",
                    "created_at": "2026-12-01T10:00:00+00:00",
                    "last_updated": "2026-12-01T10:00:00+00:00",
                    "sync_token": SYNC_TOKEN,
                }
            }
        },
    }


@pytest.mark.usefixtures("stored_records")
async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Diagnostics hold the entry, the cloud's payloads and the Access code records.

    Personal data, PINs and code names among it, is redacted.
    """
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    assert diagnostics == snapshot
    assert diagnostics["locks"][0]["access_codes"][0]["slot"] == 3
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
        PIN,
        CODE_NAME,
        SYNC_TOKEN,
    ):
        assert secret not in text
