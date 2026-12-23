"""Tests for the shared test helpers and mocks."""

import logging
from unittest.mock import AsyncMock

from aiokwikset import (
    DeviceDetails,
    DeviceEvent,
    HistoryPage,
    HomeDevices,
    LockStatus,
    TokenSet,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.kwikset.const import CONF_HOME_ID, CONF_TOKENS
from homeassistant.const import CONF_EMAIL

from .common import (
    MOCK_EMAIL,
    MOCK_HOME_ID,
    MOCK_TOKENS,
    USAGE_REPORT,
    ErrorLogs,
    UsageReports,
    device_event,
    load_body,
    load_model,
    load_models,
    recorded_home_event,
    wire_keys,
)


def test_load_model_parses_a_whole_body() -> None:
    """A body the library reads whole becomes one real model, keeping its raw JSON."""
    devices = load_model(HomeDevices, "homes_v2_devices.json")

    assert isinstance(devices, HomeDevices)
    assert devices.locks[0].device_id == "device-0001"
    assert devices.raw == load_body("homes_v2_devices.json")


def test_load_models_parses_each_enveloped_item() -> None:
    """Each item of a ``data`` envelope becomes a real model."""
    details = load_models(DeviceDetails, "devices_v2.json")

    assert len(details) == 1
    assert isinstance(details[0], DeviceDetails)


def test_load_body_refuses_a_failed_request() -> None:
    """A fixture recording a refused request has no body to parse."""
    with pytest.raises(ValueError, match="failed request"):
        load_body("devices_accesscode.json")


def test_mock_config_entry_holds_a_token_set(
    mock_config_entry: MockConfigEntry,
) -> None:
    """The entry stores the Home ID and a token set the library can rebuild."""
    assert mock_config_entry.version == 7
    assert mock_config_entry.unique_id == MOCK_HOME_ID
    assert mock_config_entry.data[CONF_EMAIL] == MOCK_EMAIL
    assert mock_config_entry.data[CONF_HOME_ID] == MOCK_HOME_ID
    assert TokenSet.from_dict(mock_config_entry.data[CONF_TOKENS]) == MOCK_TOKENS


async def test_mock_auth_is_signed_in(mock_auth: AsyncMock) -> None:
    """The auth mock hands out the mock token set."""
    assert mock_auth.tokens == MOCK_TOKENS
    assert await mock_auth.refresh() == MOCK_TOKENS
    assert await mock_auth.get_id_token() == MOCK_TOKENS.id_token


async def test_mock_client_reads_answer_from_the_fixtures(
    mock_client: AsyncMock,
) -> None:
    """The client mock's reads return real models for the fixtures' Home."""
    user = await mock_client.homes.get_user()
    homes = await mock_client.homes.list()
    devices = await mock_client.homes.get_devices(MOCK_HOME_ID)
    details = await mock_client.devices.get("device-0001")
    history = await mock_client.history.get("device-0001")
    shared_users = await mock_client.homes.list_shared_users(MOCK_HOME_ID)

    assert user.email == MOCK_EMAIL
    assert homes[0].home_id == MOCK_HOME_ID
    assert isinstance(devices.locks[0].lock_status, LockStatus)
    assert isinstance(details, DeviceDetails)
    assert isinstance(history, HistoryPage)
    assert shared_users


def test_mock_client_refuses_unknown_calls(mock_client: AsyncMock) -> None:
    """The mocks are specced, so a call the library doesn't have fails."""
    with pytest.raises(AttributeError):
        mock_client.homes.no_such_call  # noqa: B018  # the access itself must fail


def test_usage_reports_collects_only_this_integrations_reports() -> None:
    """Only HA's usage reports about this integration are collected."""
    handler = UsageReports()
    logger = logging.getLogger("test_usage_reports")
    logger.addHandler(handler)
    try:
        logger.warning("%s uses a deprecated API", USAGE_REPORT)
        logger.warning("Detected that custom integration 'other' uses one too")
        logger.warning("Something else")
    finally:
        logger.removeHandler(handler)

    assert handler.messages == [f"{USAGE_REPORT} uses a deprecated API"]


def test_error_logs_collects_only_errors() -> None:
    """Only error-level records are collected."""
    handler = ErrorLogs()
    logger = logging.getLogger("test_error_logs")
    logger.addHandler(handler)
    try:
        logger.warning("Not ready yet")
        logger.error("Setup failed for %s", "an entry")
    finally:
        logger.removeHandler(handler)

    assert handler.messages == ["Setup failed for an entry"]


def test_live_updates_refuse_an_unknown_wire_key() -> None:
    """A misspelt wire key fails the test that builds it, instead of changing nothing."""
    assert "devicestatus" in wire_keys(DeviceEvent)
    with pytest.raises(ValueError, match="lockstatus"):
        device_event(lockstatus="Unlocked")
    with pytest.raises(ValueError, match="nosuchkey"):
        recorded_home_event("ShareHome", nosuchkey="x")
