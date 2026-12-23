"""The Kwikset Smart Locks integration."""

from collections.abc import Mapping
import logging
from typing import Any, Final

from aiokwikset import (
    ApiError,
    KwiksetAuth,
    KwiksetClient,
    KwiksetConnectionError,
    ReauthRequiredError,
    TokenSet,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .access_codes import AccessCodeStore
from .config_flow import KwiksetConfigFlow
from .const import CLIENT_DEVICE_NAME, CONF_HOME_ID, CONF_TOKENS, DOMAIN
from .coordinator import (
    KwiksetConfigEntry,
    KwiksetCoordinator,
    KwiksetRuntimeData,
    kwikset_identifier,
)
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# The Access code records every Home shares, read once in async_setup
ACCESS_CODES: HassKey[AccessCodeStore] = HassKey(f"{DOMAIN}_access_codes")

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.LOCK,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

# Where 0.8 (config entry v5 and v6) kept each token, by TokenSet field
_V6_TOKEN_KEYS: Final = {
    "id_token": "conf_id_token",
    "access_token": "conf_access_token",
    "refresh_token": "conf_refresh_token",
    "id_token_secondary": "conf_id_token_secondary",
    "access_token_secondary": "conf_access_token_secondary",
    "refresh_token_secondary": "conf_refresh_token_secondary",
}
# The first config entry version that stored an id token, which a TokenSet needs
_FIRST_VERSION_WITH_ID_TOKEN: Final = 5


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Read the Access code records every Home shares, and register the actions."""
    access_codes = AccessCodeStore(hass)
    await access_codes.async_load()
    hass.data[ACCESS_CODES] = access_codes
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: KwiksetConfigEntry) -> None:
    """Set up a Home from a config entry."""
    try:
        tokens = TokenSet.from_dict(entry.data[CONF_TOKENS])
    except (KeyError, TypeError, ValueError) as err:
        # Migrated from an entry that never stored a full token set
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="reauth_required"
        ) from err

    @callback
    def _async_store_tokens(new_tokens: TokenSet) -> None:
        """Keep each refreshed token set; runs under the library's refresh lock."""
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_TOKENS: new_tokens.to_dict()}
        )

    session = async_get_clientsession(hass)
    auth = KwiksetAuth(session, tokens=tokens, on_tokens=_async_store_tokens)
    client = KwiksetClient(auth, session, client_device_name=CLIENT_DEVICE_NAME)

    async def _async_close() -> None:
        """Close the client, then the auth it sends requests with."""
        await client.close()
        await auth.close()

    # Also runs when setup fails below
    entry.async_on_unload(_async_close)

    async def _async_close_on_stop(_: Event) -> None:
        """Close while HA's session is still open: it closes later in the stop.

        HA doesn't unload entries when it stops, so without this, live updates end
        only when the session closes under them, then try to reconnect and refresh.
        """
        await _async_close()

    # Not async_listen_once: removing that listener once it fired logs an error
    entry.async_on_unload(
        hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _async_close_on_stop)
    )

    try:
        user = await client.homes.get_user()
    except ReauthRequiredError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="reauth_required"
        ) from err
    except KwiksetConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err
    except ApiError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="api_error",
            translation_placeholders={"error": str(err)},
        ) from err

    coordinator = KwiksetCoordinator(hass, entry, client, hass.data[ACCESS_CODES])
    # Starts live updates, then reads every Lock; raises if either fails
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = KwiksetRuntimeData(
        auth=auth, client=client, user=user, coordinator=coordinator
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: KwiksetConfigEntry) -> None:
    """Unload a config entry; closing the client is registered with the entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: KwiksetConfigEntry, device: DeviceEntry
) -> bool:
    """Allow removing a Lock's device only once the Home no longer has the Lock.

    The Home's own device stays while the entry does.
    """
    coordinator = entry.runtime_data.coordinator
    kwikset_id = kwikset_identifier(device)
    return kwikset_id is None or (
        kwikset_id not in coordinator.data.locks and kwikset_id != coordinator.home_id
    )


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Migrate a 0.8 config entry (v1 to v6) to v7.

    v5 and v6 entries keep their sign-in: their six token keys and email become one
    token set. Anything older, or with a token missing, reaches v7 without tokens, and
    setup then starts reauth. The stored password and every other 0.8 key are dropped.
    HA itself refuses entries newer than v7, so they never get here.
    """
    if entry.version >= KwiksetConfigFlow.VERSION:
        return
    tokens = (
        _rebuild_tokens(entry.data)
        if entry.version >= _FIRST_VERSION_WITH_ID_TOKEN
        else None
    )
    # Every 0.8 entry stored the Home ID, which is also its unique ID
    data: dict[str, Any] = {CONF_HOME_ID: entry.data.get(CONF_HOME_ID, entry.unique_id)}
    if CONF_EMAIL in entry.data:
        data[CONF_EMAIL] = entry.data[CONF_EMAIL]
    if tokens is not None:
        data[CONF_TOKENS] = tokens.to_dict()
    _LOGGER.debug(
        "Migrating config entry from version %s to %s (tokens kept: %s)",
        entry.version,
        KwiksetConfigFlow.VERSION,
        tokens is not None,
    )
    hass.config_entries.async_update_entry(
        entry,
        data=data,
        version=KwiksetConfigFlow.VERSION,
        minor_version=KwiksetConfigFlow.MINOR_VERSION,
    )


def _rebuild_tokens(data: Mapping[str, Any]) -> TokenSet | None:
    """Build a token set from 0.8's token keys, or None if one it needs is missing."""
    values = {field: data.get(key) for field, key in _V6_TOKEN_KEYS.items()}
    tokens = {
        field: value if isinstance(value, str) and value else None
        for field, value in values.items()
    }
    email = data.get(CONF_EMAIL)
    id_token = tokens["id_token"]
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]
    if not (
        isinstance(email, str) and email and id_token and access_token and refresh_token
    ):
        return None
    return TokenSet(
        email=email,
        id_token=id_token,
        access_token=access_token,
        refresh_token=refresh_token,
        id_token_secondary=tokens["id_token_secondary"],
        access_token_secondary=tokens["access_token_secondary"],
        refresh_token_secondary=tokens["refresh_token_secondary"],
    )
