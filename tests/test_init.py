"""Tests for setting up, unloading and migrating the integration's config entry."""

import dataclasses
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call

from aiokwikset import ApiError, KwiksetConnectionError, ReauthRequiredError, TokenSet
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.kwikset.const import (
    CONF_HOME_ID,
    CONF_REFRESH_INTERVAL,
    CONF_TOKENS,
    DOMAIN,
)
from custom_components.kwikset.coordinator import KwiksetRuntimeData
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_EMAIL, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .common import MOCK_EMAIL, MOCK_HOME_ID, MOCK_HOME_NAME, MOCK_TOKENS
from .conftest import PatchedLibrary

pytestmark = pytest.mark.usefixtures("mock_setup_library")


def _reauth_started(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    """Return whether a reauth flow and HA's reauth repair issue exist for ``entry``."""
    flows = [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_REAUTH
        and flow["context"].get("entry_id") == entry.entry_id
    ]
    issue = ir.async_get(hass).async_get_issue(
        "homeassistant", f"config_entry_reauth_{DOMAIN}_{entry.entry_id}"
    )
    return bool(flows) and issue is not None


async def test_setup_and_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_library: PatchedLibrary,
    mock_auth: AsyncMock,
    mock_client: AsyncMock,
) -> None:
    """A current entry signs in from its stored tokens on HA's session, then unloads.

    Unload closes the client before the auth it sends requests with.
    """
    auth_class = mock_setup_library.auth_class
    client_class = mock_setup_library.client_class
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    session = async_get_clientsession(hass)
    assert auth_class.call_args.args == (session,)
    assert auth_class.call_args.kwargs["tokens"] == MOCK_TOKENS
    client_class.assert_called_once_with(
        mock_auth, session, client_device_name="HomeAsst"
    )
    mock_client.homes.get_user.assert_awaited_once_with()
    runtime_data = mock_config_entry.runtime_data
    assert isinstance(runtime_data, KwiksetRuntimeData)
    assert runtime_data.auth is mock_auth
    assert runtime_data.client is mock_client
    assert runtime_data.user.email == MOCK_EMAIL

    closed = MagicMock()
    closed.attach_mock(mock_client.close, "client")
    closed.attach_mock(mock_auth.close, "auth")
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    # Read the entry back: mypy still holds mock_config_entry.state narrowed to LOADED
    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry is not None
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert closed.mock_calls == [call.client(), call.auth()]


async def test_stop_closes_client(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_auth: AsyncMock,
    mock_client: AsyncMock,
) -> None:
    """HA's stop closes the client and auth, which HA's own stop doesn't unload.

    The library's close is safe to repeat, so an unload afterwards closes again.
    """
    closed = MagicMock()
    closed.attach_mock(mock_client.close, "client")
    closed.attach_mock(mock_auth.close, "auth")

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.LOADED
    assert closed.mock_calls == [call.client(), call.auth()]

    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert closed.mock_calls == [call.client(), call.auth()] * 2


async def test_refreshed_tokens_are_stored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_setup_library: PatchedLibrary,
) -> None:
    """Each token set the library refreshes is written to the entry."""
    auth_class = mock_setup_library.auth_class
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    refreshed = dataclasses.replace(MOCK_TOKENS, id_token="refreshed-id-token")

    # The library calls on_tokens on the event loop, under its refresh lock
    result = auth_class.call_args.kwargs["on_tokens"](refreshed)

    assert result is None
    assert mock_config_entry.data[CONF_TOKENS] == refreshed.to_dict()
    assert mock_config_entry.data[CONF_HOME_ID] == MOCK_HOME_ID
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (KwiksetConnectionError("unreachable"), ConfigEntryState.SETUP_RETRY),
        (ApiError(500, None, "server error"), ConfigEntryState.SETUP_RETRY),
        (ReauthRequiredError("refused"), ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_setup_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_auth: AsyncMock,
    mock_client: AsyncMock,
    error: Exception,
    state: ConfigEntryState,
) -> None:
    """A failed first call retries later, or starts reauth; the client and auth close."""
    mock_client.homes.get_user.side_effect = error
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is state
    assert _reauth_started(hass, mock_config_entry) is (
        state is ConfigEntryState.SETUP_ERROR
    )
    mock_client.close.assert_awaited_once()
    mock_auth.close.assert_awaited_once()


@pytest.mark.parametrize(
    "tokens",
    [None, {"email": MOCK_EMAIL}, {**MOCK_TOKENS.to_dict(), "id_token": 7}],
    ids=["missing", "incomplete", "not_strings"],
)
async def test_setup_without_usable_tokens_starts_reauth(
    hass: HomeAssistant, mock_client: AsyncMock, tokens: dict[str, Any] | None
) -> None:
    """An entry without a token set the library can rebuild asks to sign in again."""
    data: dict[str, Any] = {CONF_EMAIL: MOCK_EMAIL, CONF_HOME_ID: MOCK_HOME_ID}
    if tokens is not None:
        data[CONF_TOKENS] = tokens
    entry = MockConfigEntry(
        domain=DOMAIN, version=7, minor_version=1, unique_id=MOCK_HOME_ID, data=data
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert _reauth_started(hass, entry)
    mock_client.homes.get_user.assert_not_awaited()


# 0.8's config entry data, by version. Each version added keys to the one before.
V2_DATA: dict[str, Any] = {
    CONF_EMAIL: MOCK_EMAIL,
    CONF_HOME_ID: MOCK_HOME_ID,
    "conf_refresh_token": MOCK_TOKENS.refresh_token,
}
V3_DATA = {**V2_DATA, "conf_access_token": MOCK_TOKENS.access_token}
V4_DATA = {**V3_DATA, CONF_REFRESH_INTERVAL: 30}
# v4 -> v5 stored an empty placeholder id token, which a later login replaced
V5_DATA = {**V4_DATA, "conf_id_token": MOCK_TOKENS.id_token}
V6_DATA = {
    **V5_DATA,
    "conf_id_token_secondary": "mock-id-token-2",
    "conf_access_token_secondary": "mock-access-token-2",
    "conf_refresh_token_secondary": "mock-refresh-token-2",
    "save_password": True,
    "stored_password": "test-password",
}
V6_TOKENS = dataclasses.replace(
    MOCK_TOKENS,
    id_token_secondary="mock-id-token-2",
    access_token_secondary="mock-access-token-2",
    refresh_token_secondary="mock-refresh-token-2",
)


def _old_entry(version: int, data: dict[str, Any]) -> MockConfigEntry:
    """Return a 0.8 config entry of ``version`` holding ``data``."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=version,
        unique_id=MOCK_HOME_ID,
        title=MOCK_HOME_NAME,
        data=data,
        options={CONF_REFRESH_INTERVAL: 120},
    )


@pytest.mark.parametrize(
    ("version", "data", "tokens"),
    [
        (5, V5_DATA, MOCK_TOKENS),
        # v5 entries made by 0.8's own flow held no backup-region tokens
        (5, {**V5_DATA, "conf_id_token_secondary": None}, MOCK_TOKENS),
        (6, V6_DATA, V6_TOKENS),
    ],
)
async def test_migrate_with_tokens(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    version: int,
    data: dict[str, Any],
    tokens: TokenSet,
    mock_setup_library: PatchedLibrary,
    mock_auth: AsyncMock,
) -> None:
    """A v5 or v6 entry keeps its sign-in: its six token keys become one token set."""
    entry = _old_entry(version, data)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (7, 1)
    assert entry.data == {
        CONF_EMAIL: MOCK_EMAIL,
        CONF_HOME_ID: MOCK_HOME_ID,
        CONF_TOKENS: tokens.to_dict(),
    }
    assert entry.options == {CONF_REFRESH_INTERVAL: 120}
    assert entry.unique_id == MOCK_HOME_ID
    # Loaded from the rebuilt token set, without signing in
    assert mock_setup_library.auth_class.call_args.kwargs["tokens"] == tokens
    mock_auth.login.assert_not_awaited()
    mock_client.homes.get_user.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("version", "data"),
    [
        (1, V2_DATA),
        (2, V2_DATA),
        (3, V3_DATA),
        (4, V4_DATA),
        # The v4 -> v5 placeholder: no id token was ever stored
        (5, {**V5_DATA, "conf_id_token": ""}),
        (6, {**V6_DATA, "conf_access_token": None}),
        (6, {key: value for key, value in V6_DATA.items() if key != CONF_EMAIL}),
    ],
    ids=["v1", "v2", "v3", "v4", "v5_placeholder", "v6_no_access", "v6_no_email"],
)
async def test_migrate_without_usable_tokens(
    hass: HomeAssistant, mock_client: AsyncMock, version: int, data: dict[str, Any]
) -> None:
    """An entry without a full token set reaches v7 without one, then asks for reauth."""
    entry = _old_entry(version, data)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (entry.version, entry.minor_version) == (7, 1)
    assert CONF_TOKENS not in entry.data
    assert entry.data[CONF_HOME_ID] == MOCK_HOME_ID
    assert entry.data.get(CONF_EMAIL) == data.get(CONF_EMAIL)
    assert set(entry.data) <= {CONF_EMAIL, CONF_HOME_ID}
    assert entry.options == {CONF_REFRESH_INTERVAL: 120}
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert _reauth_started(hass, entry)
    mock_client.homes.get_user.assert_not_awaited()


@pytest.mark.expect_setup_error
async def test_migrate_from_a_newer_version_is_refused(hass: HomeAssistant) -> None:
    """An entry written by a newer release is left alone, as HA does for downgrades."""
    entry = MockConfigEntry(domain=DOMAIN, version=8, unique_id=MOCK_HOME_ID)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert entry.version == 8


async def test_migrate_a_v7_entry_changes_nothing(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A v7 entry of another minor version keeps its data (no v7 minor step exists yet)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=7,
        minor_version=2,
        unique_id=MOCK_HOME_ID,
        data=dict(mock_config_entry.data),
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (7, 2)
    assert entry.data == mock_config_entry.data


async def test_migrate_without_a_stored_home_id(hass: HomeAssistant) -> None:
    """An entry missing its Home ID key takes it from its unique ID, the same value."""
    data = {key: value for key, value in V6_DATA.items() if key != CONF_HOME_ID}
    entry = _old_entry(6, data)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.data[CONF_HOME_ID] == MOCK_HOME_ID
    assert entry.state is ConfigEntryState.LOADED
