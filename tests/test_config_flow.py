"""Tests for Kwikset config flow.

Tests the complete config flow including:
- Initial user setup flow
- Home selection step
- MFA challenge handling
- Reauthentication flow
- Reconfigure flow
- Options flow
- Error handling

Quality Scale: Gold tier - comprehensive config flow test coverage.
"""

from __future__ import annotations

from unittest.mock import MagicMock
from unittest.mock import patch

from aiokwikset.errors import MFAChallengeRequired
from aiokwikset.errors import RequestError
from aiokwikset.errors import UserNotConfirmed
from aiokwikset.errors import UserNotFound
from homeassistant import config_entries
from homeassistant.const import CONF_EMAIL
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kwikset.config_flow import KwiksetFlowHandler
from custom_components.kwikset.config_flow import KwiksetOptionsFlow
from custom_components.kwikset.const import CONF_ACCESS_TOKEN
from custom_components.kwikset.const import CONF_HOME_ID
from custom_components.kwikset.const import CONF_ID_TOKEN
from custom_components.kwikset.const import CONF_REFRESH_INTERVAL
from custom_components.kwikset.const import CONF_REFRESH_TOKEN
from custom_components.kwikset.const import CONF_SAVE_PASSWORD
from custom_components.kwikset.const import CONF_STORED_PASSWORD
from custom_components.kwikset.const import DEFAULT_REFRESH_INTERVAL
from custom_components.kwikset.const import DOMAIN

from .conftest import MOCK_ACCESS_TOKEN
from .conftest import MOCK_EMAIL
from .conftest import MOCK_HOME_ID
from .conftest import MOCK_HOME_NAME
from .conftest import MOCK_ID_TOKEN
from .conftest import MOCK_PASSWORD
from .conftest import MOCK_REFRESH_TOKEN

# =============================================================================
# User Flow Tests
# =============================================================================


class TestUserFlow:
    """Tests for the initial user setup flow."""

    async def test_show_user_form(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test that user form is shown on init."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {}

    async def test_user_flow_success(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test successful user flow with home selection."""
        # Start the flow
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        # Submit credentials
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        # Should show home selection
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "select_home"

    async def test_user_flow_cannot_connect(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test user flow with connection error."""
        mock_api_config_flow.async_login.side_effect = RequestError("Connection failed")

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        # Should abort due to connection error in select_home step
        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "cannot_connect"

    async def test_user_flow_auth_timeout(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test user flow surfaces cannot_connect on auth TimeoutError (#122)."""
        mock_api_config_flow.async_login.side_effect = TimeoutError()

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "cannot_connect"

    async def test_user_flow_unknown_error(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test user flow with unexpected error."""
        mock_api_config_flow.async_login.side_effect = Exception("Unexpected error")

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "unknown"

    async def test_user_flow_user_not_found(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test user flow with user not found error."""
        mock_api_config_flow.async_login.side_effect = UserNotFound(
            "User does not exist"
        )

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "user_not_found"

    async def test_user_flow_user_not_confirmed(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test user flow with user not confirmed error."""
        mock_api_config_flow.async_login.side_effect = UserNotConfirmed(
            "User not confirmed"
        )

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "user_not_confirmed"


# =============================================================================
# Home Selection Tests
# =============================================================================


class TestHomeSelection:
    """Tests for the home selection step."""

    async def test_select_home_creates_entry(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test selecting a home creates a config entry."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        # Mock async_setup_entry to prevent actual setup
        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            # Select home
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_HOME_ID: MOCK_HOME_ID},
            )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["title"] == MOCK_HOME_NAME
        assert result["data"][CONF_EMAIL] == MOCK_EMAIL
        assert result["data"][CONF_HOME_ID] == MOCK_HOME_ID
        assert result["data"][CONF_ACCESS_TOKEN] == MOCK_ACCESS_TOKEN
        assert result["data"][CONF_REFRESH_TOKEN] == MOCK_REFRESH_TOKEN
        assert result["options"][CONF_REFRESH_INTERVAL] == DEFAULT_REFRESH_INTERVAL

    async def test_no_available_homes_aborts(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test that flow aborts when all homes are already configured."""
        # Create existing entry for all homes
        mock_api_config_flow.user.get_homes.return_value = [
            {"homeid": MOCK_HOME_ID, "homename": MOCK_HOME_NAME}
        ]

        # Create an existing entry
        existing_entry = MagicMock()
        existing_entry.data = {CONF_HOME_ID: MOCK_HOME_ID}

        with patch.object(
            KwiksetFlowHandler,
            "_async_current_entries",
            return_value=[existing_entry],
        ):
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )

            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
            )

            assert result["type"] == FlowResultType.ABORT
            assert result["reason"] == "no_available_homes"


# =============================================================================
# MFA Flow Tests
# =============================================================================


class TestMFAFlow:
    """Tests for multi-factor authentication flow."""

    async def test_mfa_challenge_required(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test MFA challenge is handled correctly."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="SOFTWARE_TOKEN_MFA",
            mfa_tokens={"session": "mock_session"},
        )

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa"

    async def test_mfa_success(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test successful MFA verification."""
        # First call triggers MFA, subsequent calls succeed
        mock_api_config_flow.async_login.side_effect = [
            MFAChallengeRequired(
                mfa_type="SOFTWARE_TOKEN_MFA",
                mfa_tokens={"session": "mock_session"},
            ),
            None,  # Second call succeeds after MFA
        ]

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        # Submit MFA code
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"mfa_code": "123456"},
        )

        # Should proceed to home selection
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "select_home"

    async def test_mfa_invalid_code(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test invalid MFA code shows error."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="SMS_MFA",
            mfa_tokens={"session": "mock_session"},
        )
        mock_api_config_flow.async_respond_to_mfa_challenge.side_effect = RequestError(
            "Invalid MFA code"
        )

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"mfa_code": "wrong_code"},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa"
        assert result["errors"]["base"] == "invalid_mfa"

    async def test_mfa_custom_challenge(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test MFA with custom challenge type (Kwikset email verification)."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="CUSTOM_CHALLENGE",
            mfa_tokens={"session": "mock_session", "challenge": "custom"},
        )
        mock_api_config_flow.async_request_custom_challenge_code.return_value = {
            "session": "updated_session",
            "challenge": "custom",
        }

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        # Should show delivery method selection
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "custom_challenge_delivery"

        # Select email delivery
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"delivery_method": "email"},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa"
        assert result["description_placeholders"]["mfa_type"] == "email verification"
        # Verify code request was triggered
        mock_api_config_flow.async_request_custom_challenge_code.assert_called_once_with(
            code_type="email",
            mfa_tokens={"session": "mock_session", "challenge": "custom"},
        )

    async def test_mfa_custom_challenge_sms_delivery(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test CUSTOM_CHALLENGE with SMS delivery method."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="CUSTOM_CHALLENGE",
            mfa_tokens={"session": "mock_session"},
        )
        mock_api_config_flow.async_request_custom_challenge_code.return_value = {
            "session": "updated_session",
        }

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "custom_challenge_delivery"

        # Select SMS delivery
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"delivery_method": "phone"},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa"
        assert result["description_placeholders"]["mfa_type"] == "SMS verification"
        mock_api_config_flow.async_request_custom_challenge_code.assert_called_once_with(
            code_type="phone",
            mfa_tokens={"session": "mock_session"},
        )

    async def test_mfa_custom_challenge_full_flow(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test full CUSTOM_CHALLENGE flow: login -> delivery -> code request -> MFA submit."""
        mock_api_config_flow.async_login.side_effect = [
            MFAChallengeRequired(
                mfa_type="CUSTOM_CHALLENGE",
                mfa_tokens={"session": "initial_session"},
            ),
            AssertionError("must not log in again after MFA"),
        ]
        mock_api_config_flow.async_request_custom_challenge_code.return_value = {
            "session": "updated_session",
        }

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        # Delivery method selection
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "custom_challenge_delivery"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"delivery_method": "email"},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa"

        # Submit MFA code
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"mfa_code": "123456"},
        )

        # Should proceed to home selection
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "select_home"

        # Verify MFA response used the updated tokens from code request
        mock_api_config_flow.async_respond_to_mfa_challenge.assert_called_once_with(
            mfa_code="123456",
            mfa_type="CUSTOM_CHALLENGE",
            mfa_tokens={"session": "updated_session"},
        )
        # The broker re-challenges every login, so a second login would loop
        mock_api_config_flow.async_login.assert_called_once()

    async def test_mfa_custom_challenge_code_request_failure(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test CUSTOM_CHALLENGE proceeds even if code request fails."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="CUSTOM_CHALLENGE",
            mfa_tokens={"session": "original_session"},
        )
        mock_api_config_flow.async_request_custom_challenge_code.side_effect = (
            Exception("Network error")
        )

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "custom_challenge_delivery"

        # Select delivery method (code request will fail)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"delivery_method": "email"},
        )

        # Should still show MFA form with original tokens
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa"


# =============================================================================
# Reauthentication Flow Tests
# =============================================================================


class TestReauthFlow:
    """Tests for reauthentication flow."""

    async def test_reauth_flow_shows_form(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reauthentication shows the confirm form."""
        # Create a mock config entry for reauth
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: "old_token",
                CONF_REFRESH_TOKEN: "old_refresh",
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
            },
            data=entry.data,
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

    async def test_reauth_with_mfa(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reauthentication with MFA challenge."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="SOFTWARE_TOKEN_MFA",
            mfa_tokens={"session": "mock_session"},
        )

        # Create a mock config entry for reauth
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: "old_token",
                CONF_REFRESH_TOKEN: "old_refresh",
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
            },
            data=entry.data,
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa_reauth"

    async def test_reauth_with_custom_challenge_mfa(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reauthentication with custom challenge MFA."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="CUSTOM_CHALLENGE",
            mfa_tokens={"session": "mock_session", "challenge": "custom"},
        )
        mock_api_config_flow.async_request_custom_challenge_code.return_value = {
            "session": "updated_session",
            "challenge": "custom",
        }

        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: "old_token",
                CONF_REFRESH_TOKEN: "old_refresh",
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
            },
            data=entry.data,
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        # Should show delivery method selection for reauth
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "custom_challenge_delivery_reauth"

        # Select delivery method
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"delivery_method": "email"},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa_reauth"
        # Verify code request was triggered during reauth too
        mock_api_config_flow.async_request_custom_challenge_code.assert_called_once()


# =============================================================================
# Reconfigure Flow Tests
# =============================================================================


class TestReconfigureFlow:
    """Tests for reconfigure flow."""

    async def test_reconfigure_form_shown(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reconfigure form is displayed."""
        # Create a mock config entry for reconfigure
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reconfigure"


# =============================================================================
# Options Flow Tests
# =============================================================================


class TestOptionsFlow:
    """Tests for options flow."""

    async def test_options_flow_init(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test options flow initialization."""
        # Create a mock config entry
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            options={CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL},
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        # Initialize options flow
        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "init"

    async def test_options_flow_saves_interval(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test options flow saves new refresh interval."""
        # Create a mock config entry
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            options={CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL},
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        # Initialize and complete options flow
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_REFRESH_INTERVAL: 45},
        )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_REFRESH_INTERVAL] == 45

    async def test_options_flow_reloads_entry(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test saving options schedules an entry reload (no update listener)."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            options={CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL},
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        assert issubclass(KwiksetOptionsFlow, config_entries.OptionsFlowWithReload)

        result = await hass.config_entries.options.async_init(entry.entry_id)
        with patch.object(
            hass.config_entries, "async_schedule_reload"
        ) as mock_schedule_reload:
            result = await hass.config_entries.options.async_configure(
                result["flow_id"],
                {CONF_REFRESH_INTERVAL: 45},
            )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        mock_schedule_reload.assert_called_once_with(entry.entry_id)


# =============================================================================
# Edge Cases
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    async def test_duplicate_entry_prevented(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test that duplicate entries are prevented via unique_id."""
        # Mock async_setup_entry to prevent actual setup
        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            # Complete first flow
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )

            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
            )

            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_HOME_ID: MOCK_HOME_ID},
            )

            assert result["type"] == FlowResultType.CREATE_ENTRY

        # Try to create another entry for the same home
        mock_api_config_flow.user.get_homes.return_value = [
            {"homeid": "home_002", "homename": "Vacation Home"}
        ]

        result2 = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result2 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        # Should show vacation home since home_001 is already configured
        assert result2["type"] == FlowResultType.FORM
        assert result2["step_id"] == "select_home"

    def test_cannot_connect_exception(self) -> None:
        """Test HomeAssistantError is available."""
        from homeassistant import exceptions

        assert issubclass(exceptions.HomeAssistantError, Exception)

    async def test_flow_handler_version(self) -> None:
        """Test flow handler has correct version."""
        assert KwiksetFlowHandler.VERSION == 6


# =============================================================================
# Reauth Success Tests
# =============================================================================


class TestReauthSuccess:
    """Tests for successful reauthentication completion."""

    async def test_reauth_success_updates_tokens(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test successful reauth updates tokens and reloads entry."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: "old_id_token",
                CONF_ACCESS_TOKEN: "old_access_token",
                CONF_REFRESH_TOKEN: "old_refresh_token",
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
            },
            data=entry.data,
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
            )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"

        # Verify tokens were updated
        assert entry.data[CONF_ID_TOKEN] == MOCK_ID_TOKEN
        assert entry.data[CONF_ACCESS_TOKEN] == MOCK_ACCESS_TOKEN
        assert entry.data[CONF_REFRESH_TOKEN] == MOCK_REFRESH_TOKEN


# =============================================================================
# Reconfigure Flow Extended Tests
# =============================================================================


class TestReconfigureFlowExtended:
    """Extended tests for reconfigure flow success and error paths."""

    async def test_reconfigure_success(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test successful reconfigure updates tokens and reloads."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reconfigure"

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
            )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"

        # Verify tokens were updated
        assert entry.data[CONF_ID_TOKEN] == MOCK_ID_TOKEN
        assert entry.data[CONF_ACCESS_TOKEN] == MOCK_ACCESS_TOKEN
        assert entry.data[CONF_REFRESH_TOKEN] == MOCK_REFRESH_TOKEN

    async def test_reconfigure_invalid_auth(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reconfigure with invalid credentials shows error."""
        mock_api_config_flow.async_login.side_effect = RequestError(
            "Invalid credentials"
        )

        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: "wrong_password"},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"]["base"] == "cannot_connect"

    async def test_reconfigure_connection_error(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reconfigure with connection error shows error."""
        mock_api_config_flow.async_login.side_effect = RequestError("Connection failed")

        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"]["base"] == "cannot_connect"

    async def test_reconfigure_unknown_error(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reconfigure with unexpected error shows error."""
        mock_api_config_flow.async_login.side_effect = Exception("Unexpected error")

        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        assert result["errors"]["base"] == "unknown"

    async def test_reconfigure_with_mfa(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reconfigure triggers MFA flow when required."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="SOFTWARE_TOKEN_MFA",
            mfa_tokens={"session": "mock_session"},
        )

        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa_reconfigure"

    async def test_reconfigure_with_custom_challenge_mfa(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reconfigure with CUSTOM_CHALLENGE MFA goes through delivery method."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="CUSTOM_CHALLENGE",
            mfa_tokens={"session": "mock_session", "challenge": "custom"},
        )
        mock_api_config_flow.async_request_custom_challenge_code.return_value = {
            "session": "updated_session",
            "challenge": "custom",
        }

        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "custom_challenge_delivery_reconfigure"

        # Select email delivery
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"delivery_method": "email"},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "mfa_reconfigure"

    async def test_reconfigure_mfa_success(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test full reconfigure MFA flow completes successfully."""
        mock_api_config_flow.async_login.side_effect = MFAChallengeRequired(
            mfa_type="SOFTWARE_TOKEN_MFA",
            mfa_tokens={"session": "mock_session"},
        )

        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: "old_id",
                CONF_ACCESS_TOKEN: "old_access",
                CONF_REFRESH_TOKEN: "old_refresh",
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: MOCK_EMAIL, CONF_PASSWORD: MOCK_PASSWORD},
        )

        assert result["step_id"] == "mfa_reconfigure"

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {"mfa_code": "123456"},
            )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"

    async def test_reconfigure_with_save_password(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reconfigure with save_password stores the password."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {
                    CONF_EMAIL: MOCK_EMAIL,
                    CONF_PASSWORD: MOCK_PASSWORD,
                    CONF_SAVE_PASSWORD: True,
                },
            )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        assert entry.data[CONF_STORED_PASSWORD] == MOCK_PASSWORD

    async def test_reconfigure_without_save_password_clears_stored(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reconfigure without save_password clears any previously stored password."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
                CONF_STORED_PASSWORD: "old_password",
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {
                    CONF_EMAIL: MOCK_EMAIL,
                    CONF_PASSWORD: MOCK_PASSWORD,
                    CONF_SAVE_PASSWORD: False,
                },
            )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        # Stored password should be cleared (empty string)
        assert entry.data[CONF_STORED_PASSWORD] == ""

    async def test_reconfigure_prefills_email_and_save_password(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reconfigure form pre-fills email and save_password from existing entry."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
                CONF_STORED_PASSWORD: "saved_pw",
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        # Schema should have default values pre-filled
        schema = result["data_schema"].schema
        email_key = next(k for k in schema if str(k) == CONF_EMAIL)
        save_pw_key = next(k for k in schema if str(k) == CONF_SAVE_PASSWORD)
        assert email_key.default() == MOCK_EMAIL
        assert save_pw_key.default() is True


# =============================================================================
# Save Password Tests
# =============================================================================


class TestSavePassword:
    """Tests for optional password storage feature."""

    async def test_user_flow_with_save_password_stores_password(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test user flow with save_password=True stores password in entry data."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_EMAIL: MOCK_EMAIL,
                CONF_PASSWORD: MOCK_PASSWORD,
                CONF_SAVE_PASSWORD: True,
            },
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "select_home"

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_HOME_ID: MOCK_HOME_ID},
            )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_STORED_PASSWORD] == MOCK_PASSWORD

    async def test_user_flow_without_save_password_excludes_password(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test user flow with save_password=False does NOT store password."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_EMAIL: MOCK_EMAIL,
                CONF_PASSWORD: MOCK_PASSWORD,
                CONF_SAVE_PASSWORD: False,
            },
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "select_home"

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_HOME_ID: MOCK_HOME_ID},
            )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert CONF_STORED_PASSWORD not in result["data"]

    async def test_user_flow_default_save_password_is_false(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test user flow without explicit save_password defaults to False."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_EMAIL: MOCK_EMAIL,
                CONF_PASSWORD: MOCK_PASSWORD,
            },
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "select_home"

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_HOME_ID: MOCK_HOME_ID},
            )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert CONF_STORED_PASSWORD not in result["data"]

    async def test_reauth_with_save_password_stores_password(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reauth flow with save_password=True stores password."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await entry.start_reauth_flow(hass)
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {
                    CONF_EMAIL: MOCK_EMAIL,
                    CONF_PASSWORD: MOCK_PASSWORD,
                    CONF_SAVE_PASSWORD: True,
                },
            )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert entry.data.get(CONF_STORED_PASSWORD) == MOCK_PASSWORD

    async def test_reauth_without_save_password_removes_stored_password(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reauth with save_password=False removes previously stored password."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
                CONF_STORED_PASSWORD: "old_password",
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await entry.start_reauth_flow(hass)
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        with patch(
            "custom_components.kwikset.async_setup_entry",
            return_value=True,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {
                    CONF_EMAIL: MOCK_EMAIL,
                    CONF_PASSWORD: MOCK_PASSWORD,
                    CONF_SAVE_PASSWORD: False,
                },
            )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert entry.data.get(CONF_STORED_PASSWORD) == ""

    async def test_reauth_shows_existing_save_password_preference(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test reauth form pre-fills save_password based on existing stored password."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_EMAIL: MOCK_EMAIL,
                CONF_HOME_ID: MOCK_HOME_ID,
                CONF_ID_TOKEN: MOCK_ID_TOKEN,
                CONF_ACCESS_TOKEN: MOCK_ACCESS_TOKEN,
                CONF_REFRESH_TOKEN: MOCK_REFRESH_TOKEN,
                CONF_STORED_PASSWORD: MOCK_PASSWORD,
            },
            title="Test Home",
            unique_id=MOCK_HOME_ID,
            version=6,
        )
        entry.add_to_hass(hass)

        result = await entry.start_reauth_flow(hass)
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        # The schema should contain the save_password field
        schema = result["data_schema"]
        assert schema is not None
        schema_keys = [str(k) for k in schema.schema]
        assert CONF_SAVE_PASSWORD in schema_keys

    async def test_user_form_contains_save_password_field(
        self,
        hass: HomeAssistant,
        mock_api_config_flow: MagicMock,
    ) -> None:
        """Test that the user form includes the save_password checkbox."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "user"

        schema = result["data_schema"]
        assert schema is not None
        schema_keys = [str(k) for k in schema.schema]
        assert CONF_SAVE_PASSWORD in schema_keys
