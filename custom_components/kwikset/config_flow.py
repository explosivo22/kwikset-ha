"""Config flow for Kwikset Smart Locks integration.

This module implements the configuration flow for setting up Kwikset smart locks
in Home Assistant. It follows the Home Assistant config flow patterns:

Flow Steps:
    - user: Collect credentials (email/password)
    - select_home: Choose which Kwikset home to configure
    - mfa: Handle multi-factor authentication challenges
    - reauth_confirm: Allow re-entering credentials when tokens expire
    - reconfigure: Trigger device discovery without full re-setup
    - options: Configure polling interval

Architecture:
    - Uses aiokwikset library for all API communication
    - Tokens (id_token, access_token, refresh_token) are stored in config_entry.data
    - Refresh interval is stored in config_entry.options for user customization
    - Each home is a separate config entry (unique_id = home_id)
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from typing import Any

import probatio
from aiokwikset import API
from aiokwikset.errors import ConnectionError as KwiksetConnectionError
from aiokwikset.errors import MFAChallengeRequired
from aiokwikset.errors import RequestError
from aiokwikset.errors import Unauthenticated
from aiokwikset.errors import UserNotConfirmed
from aiokwikset.errors import UserNotFound
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_EMAIL
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import NumberSelector
from homeassistant.helpers.selector import NumberSelectorConfig
from homeassistant.helpers.selector import NumberSelectorMode
from homeassistant.helpers.selector import SelectOptionDict
from homeassistant.helpers.selector import SelectSelector
from homeassistant.helpers.selector import SelectSelectorConfig
from homeassistant.helpers.selector import SelectSelectorMode

from .const import AUTH_CALL_TIMEOUT_SECONDS
from .const import CONF_ACCESS_TOKEN
from .const import CONF_ACCESS_TOKEN_SECONDARY
from .const import CONF_HOME_ID
from .const import CONF_ID_TOKEN
from .const import CONF_ID_TOKEN_SECONDARY
from .const import CONF_REFRESH_INTERVAL
from .const import CONF_REFRESH_TOKEN
from .const import CONF_REFRESH_TOKEN_SECONDARY
from .const import CONF_SAVE_PASSWORD
from .const import CONF_STORED_PASSWORD
from .const import DEFAULT_REFRESH_INTERVAL
from .const import DEFAULT_SAVE_PASSWORD
from .const import DOMAIN
from .const import LOGGER
from .const import MAX_REFRESH_INTERVAL
from .const import MIN_REFRESH_INTERVAL

# Schema definitions


def _get_credentials_schema(
    default_email: str = "",
    default_save_password: bool = DEFAULT_SAVE_PASSWORD,
) -> probatio.Schema:
    """Get the credentials schema with optional save password checkbox.

    Args:
        default_email: Pre-filled email address.
        default_save_password: Default value for save password checkbox.

    Returns:
        Schema for credentials form.

    """
    return probatio.Schema(
        {
            probatio.Required(CONF_EMAIL, default=default_email): str,
            probatio.Required(CONF_PASSWORD): str,
            probatio.Optional(CONF_SAVE_PASSWORD, default=default_save_password): bool,
        }
    )


CREDENTIALS_SCHEMA = _get_credentials_schema()

MFA_SCHEMA = probatio.Schema({probatio.Required("mfa_code"): str})

DELIVERY_METHOD_SCHEMA = probatio.Schema(
    {
        probatio.Required("delivery_method", default="email"): SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(value="email", label="Email"),
                    SelectOptionDict(value="phone", label="SMS"),
                ],
                mode=SelectSelectorMode.LIST,
            )
        ),
    }
)


class KwiksetFlowHandler(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle configuration of Kwikset integrations.

    Manages the complete setup process:
        1. Credential collection (email/password)
        2. API authentication (with MFA support)
        3. Home selection (one entry per Kwikset home)
        4. Token storage for persistent authentication

    Also handles reauthentication when tokens expire.
    """

    VERSION = 6

    def __init__(self) -> None:
        """Initialize the flow handler."""
        self.api: API | None = None
        self.username: str | None = None
        self.password: str | None = None
        self.home_id: str | None = None
        self.mfa_type: str | None = None
        self.mfa_tokens: dict[str, Any] | None = None
        self.delivery_method: str | None = None
        self.save_password: bool = False

    # -------------------------------------------------------------------------
    # Helper methods
    # -------------------------------------------------------------------------

    def _get_mfa_type_display(self) -> str:
        """Get human-readable MFA type for display."""
        if self.mfa_type == "SOFTWARE_TOKEN_MFA":
            return "authenticator app"
        if self.mfa_type == "CUSTOM_CHALLENGE":
            if self.delivery_method == "phone":
                return "SMS verification"
            return "email verification"
        return "SMS"

    async def _async_authenticate(self) -> str | None:
        """Authenticate with the API.

        Returns:
            str: Error key if authentication failed
            None: On success (including when MFA is required)

        """
        if not self.username or not self.password:
            return "invalid_auth"
        # Defensive cleanup: a prior abandoned attempt may have left an api
        # instance with leaked aiohttp/boto sessions.  Close it before reuse.
        await self._async_close_api()
        try:
            self.api = API(websession=async_get_clientsession(self.hass))
            async with asyncio.timeout(AUTH_CALL_TIMEOUT_SECONDS):
                await self.api.async_login(self.username, self.password)
            return None  # Success
        except MFAChallengeRequired as mfa_error:
            LOGGER.debug("MFA challenge required: %s", mfa_error.mfa_type)
            self.mfa_type = mfa_error.mfa_type
            self.mfa_tokens = mfa_error.mfa_tokens
            return None  # MFA needed, but not an error
        except TimeoutError:
            LOGGER.error(
                "Kwikset authentication timed out after %ss; Cognito may be slow",
                AUTH_CALL_TIMEOUT_SECONDS,
            )
            return "cannot_connect"
        except Unauthenticated:
            LOGGER.error("Invalid credentials")
            return "invalid_auth"
        except UserNotFound:
            LOGGER.error("User account not found in Kwikset")
            return "user_not_found"
        except UserNotConfirmed:
            LOGGER.error("User account not confirmed")
            return "user_not_confirmed"
        except (RequestError, KwiksetConnectionError) as err:
            LOGGER.error("API connection error: %s", err)
            return "cannot_connect"
        except Exception:
            LOGGER.exception("Unexpected authentication error")
            return "unknown"

    async def _async_close_api(self) -> None:
        """Close any prior API instance to release leaked sessions."""
        if self.api is None:
            return
        close = getattr(self.api, "async_close", None)
        if close is not None:
            with contextlib.suppress(Exception):
                await close()
        self.api = None

    async def _async_request_custom_challenge_code(self) -> None:
        """Request custom challenge code delivery.

        Called after the user selects a delivery method (email or SMS)
        for CUSTOM_CHALLENGE MFA. Triggers Cognito to send the
        verification code, and updates mfa_tokens with the refreshed session.
        """
        assert self.api is not None  # Set during authentication
        code_type = self.delivery_method or "email"
        try:
            async with asyncio.timeout(AUTH_CALL_TIMEOUT_SECONDS):
                updated_tokens = await self.api.async_request_custom_challenge_code(
                    code_type=code_type,
                    mfa_tokens=self.mfa_tokens,
                )
            self.mfa_tokens = updated_tokens
            LOGGER.debug("Custom challenge code requested via %s", code_type)
        except TimeoutError:
            LOGGER.error(
                "Custom challenge code request timed out after %ss",
                AUTH_CALL_TIMEOUT_SECONDS,
            )
            # Continue with existing tokens; user may still complete MFA
        except Exception:
            LOGGER.exception("Failed to request custom challenge code")
            # Continue with existing tokens; user may still complete MFA

    async def _async_complete_mfa(self, mfa_code: str) -> str | None:
        """Complete MFA verification. Returns error key or None on success."""
        assert self.api is not None  # Set during authentication
        try:
            async with asyncio.timeout(AUTH_CALL_TIMEOUT_SECONDS):
                await self.api.async_respond_to_mfa_challenge(
                    mfa_code=mfa_code,
                    mfa_type=self.mfa_type,
                    mfa_tokens=self.mfa_tokens,
                )
            LOGGER.debug("MFA authentication successful")
            # Clear MFA state after successful verification
            self.mfa_type = None
            self.mfa_tokens = None
            return None  # Success
        except TimeoutError:
            LOGGER.error(
                "MFA verification timed out after %ss",
                AUTH_CALL_TIMEOUT_SECONDS,
            )
            return "cannot_connect"
        except (RequestError, Unauthenticated):
            LOGGER.error("MFA verification failed")
            return "invalid_mfa"
        except Exception:
            LOGGER.exception("Unexpected MFA error")
            return "unknown"

    def _create_token_data(self) -> dict[str, Any]:
        """Create token data dict for config entry."""
        assert self.api is not None  # Set during authentication
        data: dict[str, Any] = {
            CONF_EMAIL: self.username,
            CONF_ID_TOKEN: self.api.id_token,
            CONF_ACCESS_TOKEN: self.api.access_token,
            CONF_REFRESH_TOKEN: self.api.refresh_token,
            CONF_ID_TOKEN_SECONDARY: self.api.id_token_secondary,
            CONF_ACCESS_TOKEN_SECONDARY: self.api.access_token_secondary,
            CONF_REFRESH_TOKEN_SECONDARY: self.api.refresh_token_secondary,
        }

        # Store password for automatic re-authentication if user opted in
        if self.save_password and self.password:
            data[CONF_STORED_PASSWORD] = self.password
            LOGGER.debug("Password will be stored for auto re-auth")
        else:
            # Explicitly clear stored password so data_updates merge removes it
            data[CONF_STORED_PASSWORD] = ""

        return data

    # -------------------------------------------------------------------------
    # Reauth flow
    # -------------------------------------------------------------------------

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication trigger."""
        self.username = entry_data.get(CONF_EMAIL)
        self.home_id = entry_data.get(CONF_HOME_ID)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reauthentication credentials."""
        errors: dict[str, str] = {}

        # Get existing save_password preference from entry
        reauth_entry = self._get_reauth_entry()
        default_save_password = bool(reauth_entry.data.get(CONF_STORED_PASSWORD))

        if user_input is not None:
            self.username = user_input[CONF_EMAIL]
            self.password = user_input[CONF_PASSWORD]
            self.save_password = user_input.get(CONF_SAVE_PASSWORD, False)

            error = await self._async_authenticate()
            if error:
                errors["base"] = error
            elif self.mfa_type:
                if self.mfa_type == "CUSTOM_CHALLENGE":
                    return await self.async_step_custom_challenge_delivery_reauth()
                return await self.async_step_mfa_reauth()
            else:
                # Clear any auth expired issue since reauth was successful
                ir.async_delete_issue(
                    self.hass, DOMAIN, f"auth_expired_{reauth_entry.entry_id}"
                )
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates=self._create_token_data(),
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_get_credentials_schema(
                default_email=self.username or "",
                default_save_password=default_save_password,
            ),
            errors=errors,
        )

    async def async_step_mfa_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle MFA during reauthentication."""
        errors: dict[str, str] = {}

        if user_input is not None:
            error = await self._async_complete_mfa(user_input["mfa_code"])
            if error:
                errors["base"] = error
            else:
                # Clear any auth expired issue since reauth was successful
                reauth_entry = self._get_reauth_entry()
                ir.async_delete_issue(
                    self.hass, DOMAIN, f"auth_expired_{reauth_entry.entry_id}"
                )
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates=self._create_token_data(),
                )

        return self.async_show_form(
            step_id="mfa_reauth",
            data_schema=MFA_SCHEMA,
            description_placeholders={"mfa_type": self._get_mfa_type_display()},
            errors=errors,
        )

    # -------------------------------------------------------------------------
    # Reconfigure flow
    # -------------------------------------------------------------------------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration to refresh credentials and discover new devices.

        Always prompts for credentials to ensure they're valid.
        This handles both new device discovery and expired token scenarios.
        """
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()

        # Pre-fill from existing entry
        default_email = entry.data.get(CONF_EMAIL, "")
        default_save_password = bool(entry.data.get(CONF_STORED_PASSWORD))

        if user_input is not None:
            self.username = user_input[CONF_EMAIL]
            self.password = user_input[CONF_PASSWORD]
            self.save_password = user_input.get(CONF_SAVE_PASSWORD, False)

            error = await self._async_authenticate()
            if error:
                errors["base"] = error
            elif self.mfa_type:
                if self.mfa_type == "CUSTOM_CHALLENGE":
                    return await self.async_step_custom_challenge_delivery_reconfigure()
                return await self.async_step_mfa_reconfigure()
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates=self._create_token_data(),
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_get_credentials_schema(
                default_email=default_email,
                default_save_password=default_save_password,
            ),
            errors=errors,
        )

    # -------------------------------------------------------------------------
    # Initial setup flow
    # -------------------------------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle initial user credentials."""
        if user_input is None:
            return self.async_show_form(
                step_id="user",
                data_schema=CREDENTIALS_SCHEMA,
                errors={},
            )

        self.username = user_input[CONF_EMAIL]
        self.password = user_input[CONF_PASSWORD]
        self.save_password = user_input.get(CONF_SAVE_PASSWORD, False)
        return await self.async_step_select_home()

    async def async_step_select_home(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle home selection."""
        if user_input is None or CONF_HOME_ID not in user_input:
            error = await self._async_authenticate()
            if error:
                return self.async_abort(reason=error)
            if self.mfa_type:
                if self.mfa_type == "CUSTOM_CHALLENGE":
                    return await self.async_step_custom_challenge_delivery()
                return await self.async_step_mfa()
            return await self._async_show_home_selection()

        self.home_id = user_input[CONF_HOME_ID]
        await self.async_set_unique_id(str(self.home_id))
        self._abort_if_unique_id_configured()
        return await self.async_step_install()

    async def _async_show_home_selection(self) -> ConfigFlowResult:
        """Show the home picker for the already authenticated client.

        Must not log in again: the broker answers every login with a fresh MFA
        challenge (and a new code), so re-authenticating after a verified code
        would loop the user back to the delivery step.
        """
        # Get available homes (excluding already configured ones)
        existing_homes = [
            entry.data[CONF_HOME_ID] for entry in self._async_current_entries()
        ]
        assert self.api is not None  # Set during authentication
        assert self.api.user is not None  # Set after successful authentication
        try:
            async with asyncio.timeout(AUTH_CALL_TIMEOUT_SECONDS):
                homes = await self.api.user.get_homes()
        except TimeoutError:
            LOGGER.error(
                "Fetching homes timed out after %ss",
                AUTH_CALL_TIMEOUT_SECONDS,
            )
            return self.async_abort(reason="cannot_connect")
        homes_options = {
            home["homeid"]: home["homename"]
            for home in homes
            if home["homeid"] not in existing_homes
        }

        if not homes_options:
            return self.async_abort(reason="no_available_homes")

        return self.async_show_form(
            step_id="select_home",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_HOME_ID): probatio.In(homes_options)}
            ),
        )

    async def async_step_custom_challenge_delivery(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle delivery method selection for custom challenge MFA."""
        if user_input is not None:
            self.delivery_method = user_input["delivery_method"]
            await self._async_request_custom_challenge_code()
            return await self.async_step_mfa()

        return self.async_show_form(
            step_id="custom_challenge_delivery",
            data_schema=DELIVERY_METHOD_SCHEMA,
        )

    async def async_step_custom_challenge_delivery_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle delivery method selection for custom challenge during reauth."""
        if user_input is not None:
            self.delivery_method = user_input["delivery_method"]
            await self._async_request_custom_challenge_code()
            return await self.async_step_mfa_reauth()

        return self.async_show_form(
            step_id="custom_challenge_delivery_reauth",
            data_schema=DELIVERY_METHOD_SCHEMA,
        )

    async def async_step_custom_challenge_delivery_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle delivery method selection for custom challenge during reconfigure."""
        if user_input is not None:
            self.delivery_method = user_input["delivery_method"]
            await self._async_request_custom_challenge_code()
            return await self.async_step_mfa_reconfigure()

        return self.async_show_form(
            step_id="custom_challenge_delivery_reconfigure",
            data_schema=DELIVERY_METHOD_SCHEMA,
        )

    async def async_step_mfa_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle MFA during reconfiguration."""
        errors: dict[str, str] = {}

        if user_input is not None:
            error = await self._async_complete_mfa(user_input["mfa_code"])
            if error:
                errors["base"] = error
            else:
                entry = self._get_reconfigure_entry()
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates=self._create_token_data(),
                )

        return self.async_show_form(
            step_id="mfa_reconfigure",
            data_schema=MFA_SCHEMA,
            description_placeholders={"mfa_type": self._get_mfa_type_display()},
            errors=errors,
        )

    async def async_step_mfa(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle MFA verification during initial setup."""
        errors: dict[str, str] = {}

        if user_input is not None:
            error = await self._async_complete_mfa(user_input["mfa_code"])
            if error:
                errors["base"] = error
            else:
                return await self._async_show_home_selection()

        return self.async_show_form(
            step_id="mfa",
            data_schema=MFA_SCHEMA,
            description_placeholders={"mfa_type": self._get_mfa_type_display()},
            errors=errors,
        )

    async def async_step_install(
        self, data: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create config entry at completion of flow."""
        assert self.api is not None  # Set during authentication
        assert self.api.user is not None  # Set after successful authentication
        try:
            async with asyncio.timeout(AUTH_CALL_TIMEOUT_SECONDS):
                homes = await self.api.user.get_homes()
        except TimeoutError:
            LOGGER.error(
                "Fetching homes timed out after %ss",
                AUTH_CALL_TIMEOUT_SECONDS,
            )
            return self.async_abort(reason="cannot_connect")
        entry_data: dict[str, Any] = {
            CONF_EMAIL: self.username,
            CONF_HOME_ID: self.home_id,
            CONF_ID_TOKEN: self.api.id_token,
            CONF_ACCESS_TOKEN: self.api.access_token,
            CONF_REFRESH_TOKEN: self.api.refresh_token,
            CONF_ID_TOKEN_SECONDARY: self.api.id_token_secondary,
            CONF_ACCESS_TOKEN_SECONDARY: self.api.access_token_secondary,
            CONF_REFRESH_TOKEN_SECONDARY: self.api.refresh_token_secondary,
        }

        # Store password for automatic re-authentication if user opted in
        if self.save_password and self.password:
            entry_data[CONF_STORED_PASSWORD] = self.password
            LOGGER.debug("Password will be stored for auto re-auth")

        home_name = next(
            (home["homename"] for home in homes if home["homeid"] == self.home_id),
            f"Kwikset Home {self.home_id}",
        )

        return self.async_create_entry(
            title=home_name,
            data=entry_data,
            options={CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL},
        )

    # -------------------------------------------------------------------------
    # Options flow
    # -------------------------------------------------------------------------

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Get the options flow handler."""
        return KwiksetOptionsFlow()


class KwiksetOptionsFlow(config_entries.OptionsFlowWithReload):
    """Handle options flow for Kwikset integration.

    Allows configuration of:
        - Refresh interval: How often to poll the Kwikset cloud (30-900 seconds)
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Optional(
                        CONF_REFRESH_INTERVAL,
                        default=self.config_entry.options.get(
                            CONF_REFRESH_INTERVAL, DEFAULT_REFRESH_INTERVAL
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            mode=NumberSelectorMode.SLIDER,
                            min=MIN_REFRESH_INTERVAL,
                            max=MAX_REFRESH_INTERVAL,
                            unit_of_measurement="seconds",
                        )
                    ),
                }
            ),
        )
