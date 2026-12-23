"""Config flow for Kwikset Smart Locks."""

from collections.abc import Mapping
import logging
from typing import Any, Final, Literal, override

from aiokwikset import (
    AuthError,
    KwiksetAuth,
    KwiksetClient,
    KwiksetConnectionError,
    KwiksetError,
    MFAChallenge,
    MFACodeInvalidError,
    MFARequiredError,
    TokenSet,
)
import probatio

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_CODE, CONF_EMAIL, CONF_PASSWORD, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CLIENT_DEVICE_NAME,
    CONF_HOME_ID,
    CONF_REFRESH_INTERVAL,
    CONF_TOKENS,
    DEFAULT_REFRESH_INTERVAL,
    DOMAIN,
    MAX_REFRESH_INTERVAL,
    MIN_REFRESH_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

CREDENTIALS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        probatio.Required(probatio.Secret(CONF_PASSWORD)): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)

# The mfa form's "send a new code" checkbox
CONF_RESEND: Final = "resend"

MFA_SCHEMA = probatio.Schema(
    {
        probatio.Optional(probatio.Secret(CONF_CODE)): TextSelector(
            TextSelectorConfig(autocomplete="one-time-code")
        ),
        probatio.Optional(CONF_RESEND, default=False): BooleanSelector(),
    }
)

OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_REFRESH_INTERVAL): NumberSelector(
            NumberSelectorConfig(
                min=MIN_REFRESH_INTERVAL,
                max=MAX_REFRESH_INTERVAL,
                step=1,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement=UnitOfTime.SECONDS,
            )
        ),
    }
)


def _error_key(err: KwiksetError) -> str:
    """Return the form error for a failed library call (the spec's error mapping).

    ``MFACodeInvalidError`` is handled where it is raised, since it carries the next
    challenge. Every other auth error means the sign-in was refused.
    """
    if isinstance(err, AuthError):
        return "invalid_auth"
    if isinstance(err, KwiksetConnectionError):
        return "cannot_connect"
    _LOGGER.debug("The cloud refused the request: %s", err)
    return "unknown"


class KwiksetConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a Kwikset Home."""

    VERSION = 7
    MINOR_VERSION = 1

    # Set by the sign-in step before any later step reads them
    _auth: KwiksetAuth
    _tokens: TokenSet
    _challenge: MFAChallenge
    _homes: dict[str, str]

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return KwiksetOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to add a Home."""
        return await self._async_step_sign_in(user_input)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start signing in again after the cloud refused the stored tokens."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in again to the account that holds the entry's Home."""
        return await self._async_step_sign_in(user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in again, with this or another account that shares the Home."""
        return await self._async_step_sign_in(user_input)

    @callback
    def _existing_entry(self) -> ConfigEntry | None:
        """Return the entry a reauth or reconfigure flow updates; None for a new one."""
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    async def _async_step_sign_in(
        self, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Sign in with an email and password: the first step of every flow."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._auth = KwiksetAuth(async_get_clientsession(self.hass))
            try:
                self._tokens = await self._auth.login(
                    user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
                )
            except MFARequiredError as err:
                self._challenge = err.challenge
                return await self.async_step_mfa()
            except KwiksetError as err:
                errors["base"] = _error_key(err)
            except Exception:
                _LOGGER.exception("Unexpected error while signing in")
                errors["base"] = "unknown"
            else:
                return await self._async_signed_in()
        return self._show_credentials(errors)

    @callback
    def _show_credentials(self, errors: dict[str, str]) -> ConfigFlowResult:
        """Show the sign-in form of this flow's first step, with any error."""
        step_id = "user"
        if self.source == SOURCE_REAUTH:
            step_id = "reauth_confirm"
        elif self.source == SOURCE_RECONFIGURE:
            step_id = "reconfigure"
        schema = CREDENTIALS_SCHEMA
        if entry := self._existing_entry():
            schema = self.add_suggested_values_to_schema(
                schema, {CONF_EMAIL: entry.data.get(CONF_EMAIL)}
            )
        return self.async_show_form(step_id=step_id, data_schema=schema, errors=errors)

    async def async_step_mfa(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Finish signing in with the code the broker sent, or send a new one."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CONF_RESEND):
                if error := await self._async_resend_mfa():
                    errors["base"] = error
            elif not (code := user_input.get(CONF_CODE)):
                errors["base"] = "invalid_mfa"
            else:
                try:
                    self._tokens = await self._auth.verify_mfa(self._challenge, code)
                except MFACodeInvalidError as err:
                    # The broker opened a new session: the next code goes with it
                    self._challenge = err.challenge
                    errors["base"] = "invalid_mfa"
                except KwiksetError as err:
                    errors["base"] = _error_key(err)
                except Exception:
                    _LOGGER.exception("Unexpected error while checking the MFA code")
                    errors["base"] = "unknown"
                else:
                    return await self._async_signed_in()
        return self.async_show_form(
            step_id="mfa",
            data_schema=MFA_SCHEMA,
            errors=errors,
        )

    async def _async_resend_mfa(self) -> str | None:
        """Send a new code by the medium the last one went by; return any error."""
        medium: Literal["phone", "email"] = (
            "phone" if self._challenge.medium == "phone" else "email"
        )
        try:
            self._challenge = await self._auth.resend_mfa(self._challenge, medium)
        except KwiksetError as err:
            return _error_key(err)
        except Exception:
            _LOGGER.exception("Unexpected error while sending a new MFA code")
            return "unknown"
        return None

    async def _async_signed_in(self) -> ConfigFlowResult:
        """List the account's Homes, then pick one or update the existing entry.

        If they can't be listed, the sign-in form shows why: the tokens may be fine,
        but signing in again is the only retry a form offers.
        """
        client = KwiksetClient(
            self._auth,
            async_get_clientsession(self.hass),
            client_device_name=CLIENT_DEVICE_NAME,
        )
        try:
            homes = await client.homes.list()
        except KwiksetError as err:
            return self._show_credentials({"base": _error_key(err)})
        except Exception:
            _LOGGER.exception("Unexpected error while listing the Homes")
            return self._show_credentials({"base": "unknown"})
        finally:
            await client.close()
        self._homes = {home.home_id: home.name for home in homes}
        if (entry := self._existing_entry()) is None:
            return await self.async_step_select_home()
        # The account must still hold the entry's Home. If it doesn't, the flow's
        # unique ID is cleared, so the mismatch check below aborts with wrong_account.
        await self.async_set_unique_id(
            entry.unique_id if entry.unique_id in self._homes else None,
            raise_on_progress=False,
        )
        self._abort_if_unique_id_mismatch(reason="wrong_account")
        return self.async_update_reload_and_abort(
            entry,
            data_updates={
                CONF_EMAIL: self._tokens.email,
                CONF_TOKENS: self._tokens.to_dict(),
            },
        )

    async def async_step_select_home(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the Home this entry is for."""
        if user_input is not None:
            home_id = user_input[CONF_HOME_ID]
            await self.async_set_unique_id(home_id)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=self._homes[home_id],
                data={
                    CONF_EMAIL: self._tokens.email,
                    CONF_HOME_ID: home_id,
                    CONF_TOKENS: self._tokens.to_dict(),
                },
                options={CONF_REFRESH_INTERVAL: DEFAULT_REFRESH_INTERVAL},
            )
        configured = self._async_current_ids()
        available = {
            home_id: name
            for home_id, name in self._homes.items()
            if home_id not in configured
        }
        if not available:
            return self.async_abort(reason="no_available_homes")
        return self.async_show_form(
            step_id="select_home",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_HOME_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=home_id, label=name)
                                for home_id, name in available.items()
                            ]
                        )
                    )
                }
            ),
        )


class KwiksetOptionsFlow(OptionsFlowWithReload):
    """Set how often to poll while live updates reconnect; the entry then reloads."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show or store the refresh interval."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_REFRESH_INTERVAL: int(user_input[CONF_REFRESH_INTERVAL])}
            )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA,
                {
                    CONF_REFRESH_INTERVAL: self.config_entry.options.get(
                        CONF_REFRESH_INTERVAL, DEFAULT_REFRESH_INTERVAL
                    )
                },
            ),
        )
