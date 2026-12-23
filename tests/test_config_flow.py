"""Tests for the Kwikset config flow."""

import dataclasses
from typing import Any
from unittest.mock import AsyncMock

from aiokwikset import (
    ApiError,
    InvalidCredentialsError,
    KwiksetConnectionError,
    MFACodeInvalidError,
    MFARequiredError,
    ReauthRequiredError,
    UserNotFoundError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.kwikset.config_flow import CONF_RESEND
from custom_components.kwikset.const import (
    CONF_HOME_ID,
    CONF_REFRESH_INTERVAL,
    CONF_TOKENS,
    DEFAULT_REFRESH_INTERVAL,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState, ConfigFlowResult
from homeassistant.const import CONF_CODE, CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData

from .common import (
    MOCK_CHALLENGE,
    MOCK_EMAIL,
    MOCK_HOME_ID,
    MOCK_HOME_NAME,
    MOCK_TOKENS,
)
from .conftest import PatchedLibrary

pytestmark = pytest.mark.usefixtures("mock_flow_library")

CREDENTIALS = {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: "test-password"}


def _suggested(result: ConfigFlowResult, field: str) -> Any:
    """Return the value a form suggests for ``field`` (whatever type the field has)."""
    schema = result["data_schema"]
    assert schema is not None
    for key in schema.schema:
        if key == field:
            return (key.description or {}).get("suggested_value")
    raise AssertionError(f"The form has no {field} field")


@pytest.mark.usefixtures("mock_setup_library")
async def test_user_signs_in_without_mfa(
    hass: HomeAssistant, mock_auth: AsyncMock, mock_flow_library: PatchedLibrary
) -> None:
    """Signing in and choosing a Home creates an entry holding its token set."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_home"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOME_ID: MOCK_HOME_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_HOME_NAME
    assert result["result"].unique_id == MOCK_HOME_ID
    assert result["data"] == {
        CONF_EMAIL: MOCK_EMAIL,
        CONF_HOME_ID: MOCK_HOME_ID,
        CONF_TOKENS: MOCK_TOKENS.to_dict(),
    }
    assert result["options"] == {CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL}
    mock_auth.login.assert_awaited_once_with(MOCK_EMAIL, "test-password")
    kwargs = mock_flow_library.client_class.call_args.kwargs
    assert kwargs["client_device_name"] == "HomeAsst"
    await hass.async_block_till_done()
    assert result["result"].state is ConfigEntryState.LOADED


async def _start_mfa(hass: HomeAssistant, mock_auth: AsyncMock) -> str:
    """Sign in to an account with MFA on; return the flow ID, at the mfa step."""
    mock_auth.login.side_effect = MFARequiredError(MOCK_CHALLENGE)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    return result["flow_id"]


@pytest.mark.usefixtures("mock_setup_library")
async def test_user_signs_in_with_mfa(
    hass: HomeAssistant, mock_auth: AsyncMock
) -> None:
    """The code the broker sent finishes signing in, then the Home is chosen."""
    flow_id = await _start_mfa(hass, mock_auth)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_CODE: "123456"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_home"
    mock_auth.verify_mfa.assert_awaited_once_with(MOCK_CHALLENGE, "123456")

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOME_ID: MOCK_HOME_ID}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_TOKENS] == MOCK_TOKENS.to_dict()
    await hass.async_block_till_done()
    assert result["result"].state is ConfigEntryState.LOADED


async def test_mfa_wrong_code_retries_with_the_new_challenge(
    hass: HomeAssistant, mock_auth: AsyncMock
) -> None:
    """A rejected code shows invalid_mfa; the next try uses the broker's new session."""
    flow_id = await _start_mfa(hass, mock_auth)
    retry = dataclasses.replace(MOCK_CHALLENGE, session="mock-session-2")
    mock_auth.verify_mfa.side_effect = [MFACodeInvalidError(retry), MOCK_TOKENS]

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_CODE: "000000"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert result["errors"] == {"base": "invalid_mfa"}

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_CODE: "123456"}
    )
    assert result["step_id"] == "select_home"
    assert mock_auth.verify_mfa.await_args_list[1].args == (retry, "123456")


async def test_mfa_send_again(hass: HomeAssistant, mock_auth: AsyncMock) -> None:
    """Asking for a new code resends it by the same medium and verifies with its challenge."""
    flow_id = await _start_mfa(hass, mock_auth)
    resent = dataclasses.replace(MOCK_CHALLENGE, session="mock-session-2")
    mock_auth.resend_mfa.return_value = resent

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_CODE: "", CONF_RESEND: True}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert result["errors"] == {}
    mock_auth.resend_mfa.assert_awaited_once_with(MOCK_CHALLENGE, "email")
    mock_auth.verify_mfa.assert_not_awaited()

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_CODE: "123456"}
    )
    assert result["step_id"] == "select_home"
    mock_auth.verify_mfa.assert_awaited_once_with(resent, "123456")


async def test_mfa_without_a_code(hass: HomeAssistant, mock_auth: AsyncMock) -> None:
    """Submitting no code and no resend asks for the code again, sending nothing."""
    flow_id = await _start_mfa(hass, mock_auth)

    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "mfa"
    assert result["errors"] == {"base": "invalid_mfa"}
    mock_auth.verify_mfa.assert_not_awaited()


# Each failure the library can raise from a sign-in call, and the form error it shows
SIGN_IN_ERRORS = [
    (InvalidCredentialsError("rejected"), "invalid_auth"),
    (UserNotFoundError("no account"), "invalid_auth"),
    (KwiksetConnectionError("unreachable"), "cannot_connect"),
    (ApiError(500, None, "server error"), "unknown"),
    (RuntimeError("unexpected"), "unknown"),
]


@pytest.mark.parametrize(("error", "reason"), SIGN_IN_ERRORS)
async def test_user_sign_in_error_then_recovery(
    hass: HomeAssistant, mock_auth: AsyncMock, error: Exception, reason: str
) -> None:
    """A failed sign-in shows its error on the form, and a second try goes through."""
    mock_auth.login.side_effect = [error, MOCK_TOKENS]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": reason}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["step_id"] == "select_home"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (KwiksetConnectionError("unreachable"), "cannot_connect"),
        (ApiError(500, None, "server error"), "unknown"),
        (RuntimeError("unexpected"), "unknown"),
    ],
)
async def test_mfa_verify_error_then_recovery(
    hass: HomeAssistant, mock_auth: AsyncMock, error: Exception, reason: str
) -> None:
    """A failed verify keeps the mfa form open with its error, and a retry goes through."""
    flow_id = await _start_mfa(hass, mock_auth)
    mock_auth.verify_mfa.side_effect = [error, MOCK_TOKENS]

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_CODE: "123456"}
    )
    assert result["step_id"] == "mfa"
    assert result["errors"] == {"base": reason}

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_CODE: "123456"}
    )
    assert result["step_id"] == "select_home"
    assert mock_auth.verify_mfa.await_args_list[1].args == (MOCK_CHALLENGE, "123456")


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (KwiksetConnectionError("unreachable"), "cannot_connect"),
        (ApiError(500, None, "server error"), "unknown"),
        (RuntimeError("unexpected"), "unknown"),
    ],
)
async def test_mfa_send_again_error_then_recovery(
    hass: HomeAssistant, mock_auth: AsyncMock, error: Exception, reason: str
) -> None:
    """A failed resend shows its error; the code already sent still works."""
    flow_id = await _start_mfa(hass, mock_auth)
    mock_auth.resend_mfa.side_effect = error

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_CODE: "", CONF_RESEND: True}
    )
    assert result["step_id"] == "mfa"
    assert result["errors"] == {"base": reason}

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_CODE: "123456"}
    )
    assert result["step_id"] == "select_home"
    mock_auth.verify_mfa.assert_awaited_once_with(MOCK_CHALLENGE, "123456")


async def test_mfa_by_phone_sends_again_by_phone(
    hass: HomeAssistant, mock_auth: AsyncMock
) -> None:
    """A code that went by text message is sent again by text message."""
    by_phone = dataclasses.replace(MOCK_CHALLENGE, medium="phone")
    mock_auth.login.side_effect = MFARequiredError(by_phone)
    mock_auth.resend_mfa.return_value = by_phone
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RESEND: True}
    )
    assert result["step_id"] == "mfa"
    mock_auth.resend_mfa.assert_awaited_once_with(by_phone, "phone")


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ReauthRequiredError("refused"), "invalid_auth"),
        *SIGN_IN_ERRORS[2:],
    ],
)
async def test_listing_homes_error_then_recovery(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    error: Exception,
    reason: str,
) -> None:
    """If the Homes can't be listed, the sign-in form shows why and can be sent again."""
    homes = mock_client.homes.list.return_value
    mock_client.homes.list.side_effect = [error, homes]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": reason}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["step_id"] == "select_home"


async def test_configured_homes_are_not_offered(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A Home that already has an entry is left out of the choice."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    schema = result["data_schema"]
    assert schema is not None
    options = schema.schema[CONF_HOME_ID].config["options"]
    assert options == [{"value": "home-0002", "label": "Home 2"}]


async def test_no_homes_left_to_add(
    hass: HomeAssistant, mock_client: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """An account whose every Home is configured aborts the flow."""
    mock_config_entry.add_to_hass(hass)
    mock_client.homes.list.return_value = mock_client.homes.list.return_value[:1]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_available_homes"


async def test_duplicate_home_aborts(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A Home configured while the flow was open is not added twice."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOME_ID: MOCK_HOME_ID}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# What a fresh sign-in returns, so a test can tell the stored tokens were replaced
NEW_TOKENS = dataclasses.replace(MOCK_TOKENS, id_token="new-id-token")


@pytest.fixture
def signed_in_again(mock_auth: AsyncMock) -> None:
    """Make the next sign-in, with or without MFA, return ``NEW_TOKENS``."""
    mock_auth.login.return_value = NEW_TOKENS
    mock_auth.verify_mfa.return_value = NEW_TOKENS


@pytest.mark.usefixtures("signed_in_again", "mock_setup_library")
async def test_reauth(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """Signing in again stores the new token set and reloads the entry."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert _suggested(result, CONF_EMAIL) == MOCK_EMAIL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    # Wait for the reload the flow started, so it doesn't outlive the test
    await hass.async_block_till_done()
    assert mock_config_entry.data[CONF_TOKENS] == NEW_TOKENS.to_dict()
    assert mock_config_entry.data[CONF_HOME_ID] == MOCK_HOME_ID


@pytest.mark.usefixtures("signed_in_again", "mock_setup_library")
async def test_reauth_with_mfa(
    hass: HomeAssistant, mock_auth: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Reauth goes through the same MFA step as a new setup."""
    mock_config_entry.add_to_hass(hass)
    mock_auth.login.side_effect = MFARequiredError(MOCK_CHALLENGE)

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    # Wait for the reload the flow started, so it doesn't outlive the test
    await hass.async_block_till_done()
    assert mock_config_entry.data[CONF_TOKENS] == NEW_TOKENS.to_dict()


@pytest.mark.usefixtures("mock_setup_library")
@pytest.mark.parametrize(("error", "reason"), SIGN_IN_ERRORS)
async def test_reauth_error_then_recovery(
    hass: HomeAssistant,
    mock_auth: AsyncMock,
    mock_config_entry: MockConfigEntry,
    error: Exception,
    reason: str,
) -> None:
    """A failed sign-in during reauth shows on the reauth form, and a retry works."""
    mock_config_entry.add_to_hass(hass)
    mock_auth.login.side_effect = [error, NEW_TOKENS]

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": reason}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["reason"] == "reauth_successful"
    # Wait for the reload the flow started, so it doesn't outlive the test
    await hass.async_block_till_done()


async def test_reauth_with_another_account_aborts(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An account without the entry's Home can't take the entry over."""
    mock_config_entry.add_to_hass(hass)
    mock_client.homes.list.return_value = mock_client.homes.list.return_value[1:]

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert mock_config_entry.data[CONF_TOKENS] == MOCK_TOKENS.to_dict()


@pytest.mark.usefixtures("signed_in_again", "mock_setup_library")
async def test_reconfigure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Reconfigure signs in with another email that shares the Home."""
    mock_config_entry.add_to_hass(hass)
    other = {CONF_EMAIL: "user2@example.com", CONF_PASSWORD: "other-password"}

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert _suggested(result, CONF_EMAIL) == MOCK_EMAIL

    result = await hass.config_entries.flow.async_configure(result["flow_id"], other)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    # Wait for the reload the flow started, so it doesn't outlive the test
    await hass.async_block_till_done()
    # The email stored is the token set's, which the broker signed in
    assert mock_config_entry.data[CONF_EMAIL] == NEW_TOKENS.email
    assert mock_config_entry.data[CONF_TOKENS] == NEW_TOKENS.to_dict()


@pytest.mark.usefixtures("mock_setup_library")
@pytest.mark.parametrize(("error", "reason"), SIGN_IN_ERRORS)
async def test_reconfigure_error_then_recovery(
    hass: HomeAssistant,
    mock_auth: AsyncMock,
    mock_config_entry: MockConfigEntry,
    error: Exception,
    reason: str,
) -> None:
    """A failed sign-in during reconfigure shows on its form, and a retry works."""
    mock_config_entry.add_to_hass(hass)
    mock_auth.login.side_effect = [error, NEW_TOKENS]

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": reason}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["reason"] == "reconfigure_successful"
    # Wait for the reload the flow started, so it doesn't outlive the test
    await hass.async_block_till_done()


async def test_reconfigure_with_another_account_aborts(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reconfigure can't move the entry to an account without its Home."""
    mock_config_entry.add_to_hass(hass)
    mock_client.homes.list.return_value = []

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"


@pytest.mark.usefixtures("mock_setup_library")
async def test_options_set_the_refresh_interval(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """The options form shows the current interval and stores a new one, then reloads."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert _suggested(result, CONF_REFRESH_INTERVAL) == DEFAULT_REFRESH_INTERVAL

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_REFRESH_INTERVAL: 120}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_REFRESH_INTERVAL: 120}
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("interval", [29, 901])
async def test_options_refuse_an_interval_out_of_range(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, interval: int
) -> None:
    """The interval stays within 0.8's 30 to 900 seconds."""
    mock_config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_REFRESH_INTERVAL: interval}
        )
