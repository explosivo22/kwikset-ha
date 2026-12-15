"""Kwikset Smart Locks integration.

Uses DataUpdateCoordinator pattern with one coordinator per lock device.
Supports dynamic device discovery and proactive token refresh.

Data Flow:
    Kwikset Cloud API → aiokwikset → Coordinator → Entity platforms
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timedelta
from typing import Any

from aiokwikset import API
from aiokwikset.errors import ConnectionError as KwiksetConnectionError
from aiokwikset.errors import RequestError
from aiokwikset.errors import TokenExpiredError
from aiokwikset.errors import Unauthenticated
from homeassistant.config_entries import ConfigEntry
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .const import AUTH_CALL_TIMEOUT_SECONDS
from .const import CONF_ACCESS_TOKEN
from .const import CONF_ACCESS_TOKEN_SECONDARY
from .const import CONF_HOME_ID
from .const import CONF_ID_TOKEN
from .const import CONF_ID_TOKEN_SECONDARY
from .const import CONF_REFRESH_INTERVAL
from .const import CONF_REFRESH_TOKEN
from .const import CONF_REFRESH_TOKEN_SECONDARY
from .const import CONF_STORED_PASSWORD
from .const import DEFAULT_REFRESH_INTERVAL
from .const import DOMAIN
from .const import LOGGER
from .const import MAX_REFRESH_INTERVAL
from .const import MIN_REFRESH_INTERVAL
from .const import STORAGE_KEY
from .const import STORAGE_VERSION
from .const import WEBSOCKET_EVENT_MANAGE_DEVICE
from .const import WEBSOCKET_FALLBACK_POLL_INTERVAL
from .const import WEBSOCKET_FIELD_DEVICE_ID
from .device import KwiksetDeviceDataUpdateCoordinator
from .device import KwiksetHomeDevices
from .services import async_setup_services
from .services import async_unload_services

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.LOCK,
    Platform.SENSOR,
    Platform.SWITCH,
]
DEVICE_DISCOVERY_INTERVAL = timedelta(minutes=5)


@dataclass
class KwiksetRuntimeData:
    """Runtime data for the Kwikset integration.

    Attributes:
        client: Authenticated API client instance.
        devices: Device ID to coordinator mapping.
        known_devices: Tracked device IDs for stale device detection.
        cancel_device_discovery: Cancellation callback for discovery timer.
        websocket_subscribed: Whether websocket subscription is active.
        home_users: Cached home user list, refreshed with device discovery.
        device_discovery_failed: Whether the last device discovery failed,
            so connection errors are logged once and recovery once.
        home_devices: The home's shared device list, source of lock state.

    """

    client: API
    devices: dict[str, KwiksetDeviceDataUpdateCoordinator] = field(default_factory=dict)
    known_devices: set[str] = field(default_factory=set)
    cancel_device_discovery: Callable[[], None] | None = None
    websocket_subscribed: bool = False
    home_users: list[dict[str, Any]] = field(default_factory=list)
    device_discovery_failed: bool = False
    home_devices: KwiksetHomeDevices | None = None


# Type alias for typed ConfigEntry access (PEP 695)
type KwiksetConfigEntry = ConfigEntry[KwiksetRuntimeData]

__all__ = ["KwiksetConfigEntry", "KwiksetRuntimeData"]


# =============================================================================
# Helper Functions
# =============================================================================


def _get_update_interval(entry: KwiksetConfigEntry) -> int:
    """Get polling interval from entry options with fallback to default."""
    interval = entry.options.get(CONF_REFRESH_INTERVAL, DEFAULT_REFRESH_INTERVAL)
    return max(MIN_REFRESH_INTERVAL, min(interval, MAX_REFRESH_INTERVAL))


def _create_auth_issue(hass: HomeAssistant, entry: KwiksetConfigEntry) -> None:
    """Create a repair issue for authentication failure."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"auth_expired_{entry.entry_id}",
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="auth_expired",
        translation_placeholders={"entry_title": entry.title},
    )


async def _async_update_tokens(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    id_token: str,
    access_token: str,
    refresh_token: str,
    *,
    id_token_secondary: str | None = None,
    access_token_secondary: str | None = None,
    refresh_token_secondary: str | None = None,
) -> None:
    """Update config entry with new tokens.

    This is called by the aiokwikset library when tokens are refreshed.

    Args:
        hass: Home Assistant instance.
        entry: Config entry with stored tokens.
        id_token: New ID token.
        access_token: New access token.
        refresh_token: New refresh token.
        id_token_secondary: New backup-region ID token, if the library holds one.
        access_token_secondary: New backup-region access token, if any.
        refresh_token_secondary: New backup-region refresh token, if any.

    """
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_ID_TOKEN: id_token,
            CONF_ACCESS_TOKEN: access_token,
            CONF_REFRESH_TOKEN: refresh_token,
            CONF_ID_TOKEN_SECONDARY: id_token_secondary,
            CONF_ACCESS_TOKEN_SECONDARY: access_token_secondary,
            CONF_REFRESH_TOKEN_SECONDARY: refresh_token_secondary,
        },
    )
    LOGGER.debug("Tokens refreshed and saved to config entry")


async def async_relogin_with_stored_password(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    client: API,
) -> bool:
    """Attempt automatic re-login using a stored password.

    Returns ``True`` if re-login succeeded and tokens were persisted, ``False``
    if no stored password is available or the attempt failed.  Used both during
    initial setup and from the coordinator on first ``TokenExpiredError`` to
    avoid forcing the user through the reauth flow when credentials are saved.
    """
    stored_password = entry.data.get(CONF_STORED_PASSWORD)
    if not stored_password:
        return False
    LOGGER.info("Attempting automatic re-login with stored password")
    try:
        async with asyncio.timeout(AUTH_CALL_TIMEOUT_SECONDS):
            await client.async_login(entry.data[CONF_EMAIL], stored_password)
        assert client.user is not None
        async with asyncio.timeout(AUTH_CALL_TIMEOUT_SECONDS):
            await client.user.get_info()
    except TimeoutError:
        LOGGER.error(
            "Automatic re-login timed out after %ss",
            AUTH_CALL_TIMEOUT_SECONDS,
        )
        return False
    except Exception as login_err:
        LOGGER.error("Automatic re-login failed: %s", login_err)
        return False
    LOGGER.info("Automatic re-login successful")
    await _async_update_tokens(
        hass,
        entry,
        client.id_token or "",
        client.access_token or "",
        client.refresh_token or "",
        id_token_secondary=client.id_token_secondary,
        access_token_secondary=client.access_token_secondary,
        refresh_token_secondary=client.refresh_token_secondary,
    )
    return True


def _create_coordinator(
    hass: HomeAssistant,
    client: API,
    device: dict[str, Any],
    update_interval: int,
    entry: KwiksetConfigEntry,
    *,
    access_code_store: Store | None = None,
    access_code_data: dict[str, dict[str, Any]] | None = None,
    home_devices: KwiksetHomeDevices | None = None,
) -> KwiksetDeviceDataUpdateCoordinator:
    """Create a coordinator for a device.

    Args:
        hass: Home Assistant instance.
        client: API client for API calls.
        device: Device data from API.
        update_interval: Polling interval in seconds.
        entry: Config entry for the integration.
        access_code_store: Shared access code persistent store.
        access_code_data: Shared access code store data dict.
        home_devices: The home's shared device list, source of lock state.

    Returns:
        Configured coordinator for the device.

    """
    return KwiksetDeviceDataUpdateCoordinator(
        hass,
        api_client=client,
        device_id=device["deviceid"],
        device_name=device["devicename"],
        update_interval=update_interval,
        config_entry=entry,
        access_code_store=access_code_store,
        access_code_data=access_code_data,
        home_devices=home_devices,
    )


async def _build_device_coordinators(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    client: API,
    api_devices: list[dict[str, Any]],
    *,
    access_code_store: Store | None = None,
    access_code_data: dict[str, dict[str, Any]] | None = None,
    home_devices: KwiksetHomeDevices | None = None,
) -> dict[str, KwiksetDeviceDataUpdateCoordinator]:
    """Build coordinators for all devices and perform first refresh.

    Args:
        hass: Home Assistant instance.
        entry: Config entry for the integration.
        client: API client for API calls.
        api_devices: List of device data from API.
        access_code_store: Shared access code persistent store.
        access_code_data: Shared access code store data dict.
        home_devices: The home's shared device list, source of lock state.

    Returns:
        Dictionary mapping device IDs to their coordinators.

    """
    update_interval = _get_update_interval(entry)

    # Create all coordinators first, then initialize them in parallel
    # to reduce startup time (each first-refresh makes network calls).
    coordinators = [
        (
            device["deviceid"],
            _create_coordinator(
                hass,
                client,
                device,
                update_interval,
                entry,
                access_code_store=access_code_store,
                access_code_data=access_code_data,
                home_devices=home_devices,
            ),
        )
        for device in api_devices
    ]

    await asyncio.gather(
        *(coord.async_config_entry_first_refresh() for _, coord in coordinators)
    )

    return dict(coordinators)


async def _async_setup_websocket(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
) -> None:
    """Set up real-time websocket event monitoring.

    Subscribes to the aiokwikset subscriptions API for real-time
    device state updates. Routes events to the correct device coordinator.

    Args:
        hass: Home Assistant instance.
        entry: Config entry with runtime data.

    """
    client = entry.runtime_data.client
    email = entry.data[CONF_EMAIL]

    @callback
    def _handle_realtime_event(name: str, data: dict[str, Any]) -> None:
        """Handle incoming real-time device events."""
        if name != WEBSOCKET_EVENT_MANAGE_DEVICE:
            LOGGER.debug("Ignoring unknown websocket event: %s", name)
            return

        # The websocket payload nests the device fields under the event name key:
        # data = {"onManageDevice": {"deviceid": "...", "devicestatus": "...", ...}}
        payload = data.get(name, data) if isinstance(data.get(name), dict) else data

        device_id = payload.get(WEBSOCKET_FIELD_DEVICE_ID)
        if not device_id:
            LOGGER.debug("Websocket event missing device ID: %s", data)
            return

        coordinator = entry.runtime_data.devices.get(device_id)
        if coordinator is None:
            LOGGER.debug(
                "Websocket event for unknown device %s \u2014 ignoring",
                device_id,
            )
            return

        LOGGER.debug("Real-time event for device %s: %s", device_id, payload)
        coordinator.handle_realtime_event(payload)

    client.subscriptions.set_callback(_handle_realtime_event)

    # Register disconnect/reconnect callbacks so we can dynamically adjust
    # the polling interval.  On disconnect we restore the user-configured
    # interval; on reconnect we switch back to the heartbeat interval and
    # schedule an immediate refresh to reconcile any missed state changes.
    @callback
    def _on_websocket_disconnect() -> None:
        """Handle websocket disconnection — restore normal polling."""
        if not entry.runtime_data.websocket_subscribed:
            return
        LOGGER.warning("WebSocket disconnected — restoring normal polling")
        entry.runtime_data.websocket_subscribed = False
        _restore_user_poll_interval(entry)

    @callback
    def _on_websocket_reconnect() -> None:
        """Handle websocket reconnection — slow polling, catch-up refresh."""
        LOGGER.info("WebSocket reconnected — switching to heartbeat polling")
        entry.runtime_data.websocket_subscribed = True
        _apply_websocket_poll_interval(entry)
        # Schedule a refresh to catch state changes missed during the outage
        for coord in entry.runtime_data.devices.values():
            hass.async_create_task(coord.async_request_refresh(), eager_start=False)

    client.subscriptions.set_on_disconnect(_on_websocket_disconnect)
    client.subscriptions.set_on_reconnect(_on_websocket_reconnect)

    try:
        await client.subscriptions.async_subscribe_device(email)
        LOGGER.info("WebSocket subscription active for %s", email)
    except Exception:
        LOGGER.warning(
            "Failed to establish WebSocket subscription for %s"
            " \u2014 falling back to polling",
            email,
            exc_info=True,
        )
        return

    entry.runtime_data.websocket_subscribed = True

    # With websocket active, reduce polling to a safety-net heartbeat
    _apply_websocket_poll_interval(entry)


def _apply_websocket_poll_interval(entry: KwiksetConfigEntry) -> None:
    """Increase polling interval while websocket is providing real-time updates."""
    ws_interval = timedelta(seconds=WEBSOCKET_FALLBACK_POLL_INTERVAL)
    for coordinator in entry.runtime_data.devices.values():
        if coordinator.update_interval != ws_interval:
            LOGGER.debug(
                "WebSocket active — slowing polling for %s from %ss to %ss",
                coordinator.device_name,
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None,
                WEBSOCKET_FALLBACK_POLL_INTERVAL,
            )
            coordinator.set_update_interval(ws_interval)


def _restore_user_poll_interval(entry: KwiksetConfigEntry) -> None:
    """Restore the user-configured polling interval when websocket is down."""
    user_interval = timedelta(seconds=_get_update_interval(entry))
    for coordinator in entry.runtime_data.devices.values():
        if coordinator.update_interval != user_interval:
            LOGGER.debug(
                "WebSocket disconnected — restoring polling for %s to %ss",
                coordinator.device_name,
                user_interval.total_seconds(),
            )
            coordinator.set_update_interval(user_interval)


async def _async_get_access_code_store(
    hass: HomeAssistant,
) -> tuple[Store, dict[str, dict[str, Any]]]:
    """Load or retrieve the shared access code store."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if "access_code_store" not in domain_data:
        ac_store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        ac_data = await ac_store.async_load() or {}
        domain_data["access_code_store"] = ac_store
        domain_data["access_code_data"] = ac_data

    return domain_data["access_code_store"], domain_data["access_code_data"]


# =============================================================================
# Entry Setup / Unload
# =============================================================================


async def async_setup_entry(hass: HomeAssistant, entry: KwiksetConfigEntry) -> bool:
    """Set up Kwikset from a config entry.

    Authenticates with the API, creates device coordinators, and starts
    periodic device discovery.

    Raises:
        ConfigEntryAuthFailed: If authentication fails.
        ConfigEntryNotReady: If there's a transient connection issue.

    """
    # Get Home Assistant's shared aiohttp session (Platinum: inject-websession)
    websession = async_get_clientsession(hass)

    # Create token update callback bound to this entry
    async def token_update_callback(
        id_token: str, access_token: str, refresh_token: str
    ) -> None:
        """Update tokens when the library refreshes them."""
        # The callback signature carries only the primary tokens; the backup
        # region tokens are read from the client (aiokwikset 0.8.0+).
        await _async_update_tokens(
            hass,
            entry,
            id_token,
            access_token,
            refresh_token,
            id_token_secondary=client.id_token_secondary,
            access_token_secondary=client.access_token_secondary,
            refresh_token_secondary=client.refresh_token_secondary,
        )

    # Create API client with websession and token callback
    client = API(
        websession=websession,
        token_update_callback=token_update_callback,
    )

    # Authenticate and validate tokens using session restoration
    try:
        async with asyncio.timeout(AUTH_CALL_TIMEOUT_SECONDS):
            await client.async_authenticate_with_tokens(
                id_token=entry.data.get(CONF_ID_TOKEN, ""),
                access_token=entry.data[CONF_ACCESS_TOKEN],
                refresh_token=entry.data[CONF_REFRESH_TOKEN],
                refresh_token_secondary=entry.data.get(CONF_REFRESH_TOKEN_SECONDARY),
            )
        assert client.user is not None  # Set after authentication
        async with asyncio.timeout(AUTH_CALL_TIMEOUT_SECONDS):
            await client.user.get_info()
    except TimeoutError as err:
        raise ConfigEntryNotReady(
            f"Kwikset auth timed out after {AUTH_CALL_TIMEOUT_SECONDS}s"
        ) from err
    except (TokenExpiredError, Unauthenticated) as err:
        LOGGER.warning("Token refresh failed: %s", err)

        # Attempt automatic re-login if password is stored
        if not await async_relogin_with_stored_password(hass, entry, client):
            _create_auth_issue(hass, entry)
            raise ConfigEntryAuthFailed(err) from err
    except (RequestError, KwiksetConnectionError) as err:
        raise ConfigEntryNotReady from err

    # Fetch devices and load access code store in parallel
    assert client.device is not None  # Set after authentication
    api_devices, (access_code_store, access_code_data) = await asyncio.gather(
        client.device.get_devices(entry.data[CONF_HOME_ID]),
        _async_get_access_code_store(hass),
    )

    home_devices = KwiksetHomeDevices(client, entry.data[CONF_HOME_ID])
    devices = await _build_device_coordinators(
        hass,
        entry,
        client,
        api_devices,
        access_code_store=access_code_store,
        access_code_data=access_code_data,
        home_devices=home_devices,
    )

    # Fetch home user list for sensor
    home_users: list[dict[str, Any]] = []
    try:
        if client.home_user is not None:
            home_users = await client.home_user.get_users(entry.data[CONF_HOME_ID])
    except Exception:
        LOGGER.debug("Failed to fetch home users during setup", exc_info=True)

    # Store runtime data
    entry.runtime_data = KwiksetRuntimeData(
        client=client,
        devices=devices,
        known_devices=set(devices.keys()),
        home_users=home_users,
        home_devices=home_devices,
    )

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Register access code management services (idempotent — safe for multiple entries)
    async_setup_services(hass)

    async def _async_check_devices(_now: datetime) -> None:
        """Periodically check for new or removed devices."""
        await _async_update_devices(hass, entry)

    entry.runtime_data.cancel_device_discovery = async_track_time_interval(
        hass,
        _async_check_devices,
        DEVICE_DISCOVERY_INTERVAL,
    )

    # Set up real-time websocket subscription in the background so it
    # does not block HA startup.  The integration is fully functional with
    # polling alone; the websocket is an optional real-time enhancement.
    entry.async_create_background_task(
        hass,
        _async_setup_websocket(hass, entry),
        name=f"kwikset_websocket_setup_{entry.entry_id}",
    )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: KwiksetConfigEntry) -> bool:
    """Unload a config entry and clean up resources."""
    if entry.runtime_data.websocket_subscribed:
        try:
            await entry.runtime_data.client.subscriptions.async_unsubscribe()  # type: ignore[call-arg]
        except Exception:
            LOGGER.debug("Failed to unsubscribe from websocket", exc_info=True)
        entry.runtime_data.websocket_subscribed = False
        _restore_user_poll_interval(entry)

    if entry.runtime_data.cancel_device_discovery:
        entry.runtime_data.cancel_device_discovery()
        entry.runtime_data.cancel_device_discovery = None

    # Close the API client to cleanup resources
    if hasattr(entry.runtime_data.client, "async_close"):
        await entry.runtime_data.client.async_close()

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # Unload services only when the last config entry is being unloaded
    if unload_ok:
        loaded_entries = [
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.entry_id != entry.entry_id and e.state == ConfigEntryState.LOADED
        ]
        if not loaded_entries:
            async_unload_services(hass)
            hass.data.pop(DOMAIN, None)

    return unload_ok


# =============================================================================
# Device Discovery
# =============================================================================


async def _async_add_new_devices(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    new_device_ids: set[str],
    api_devices: list[dict[str, Any]],
) -> None:
    """Create coordinators for newly discovered devices.

    Args:
        hass: Home Assistant instance.
        entry: Config entry for the integration.
        new_device_ids: Set of new device IDs to add.
        api_devices: List of all device data from API.

    """
    runtime_data = entry.runtime_data
    update_interval = _get_update_interval(entry)

    # Get access code store references if available
    domain_data = hass.data.get(DOMAIN, {})
    ac_store = domain_data.get("access_code_store")
    ac_data = domain_data.get("access_code_data")

    for device in api_devices:
        device_id = device["deviceid"]
        if device_id in new_device_ids:
            coordinator = _create_coordinator(
                hass,
                runtime_data.client,
                device,
                update_interval,
                entry,
                access_code_store=ac_store,
                access_code_data=ac_data,
                home_devices=runtime_data.home_devices,
            )
            await coordinator.async_config_entry_first_refresh()
            runtime_data.devices[device_id] = coordinator
            runtime_data.known_devices.add(device_id)

    # Notify platforms to add entities for new devices
    hass.bus.async_fire(
        f"{DOMAIN}_new_device",
        {"entry_id": entry.entry_id, "device_ids": list(new_device_ids)},
    )


async def _async_remove_stale_devices(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    removed_device_ids: set[str],
) -> None:
    """Remove devices no longer present in the API.

    Args:
        hass: Home Assistant instance.
        entry: Config entry for the integration.
        removed_device_ids: Set of device IDs to remove.

    """
    runtime_data = entry.runtime_data
    device_registry = dr.async_get(hass)

    for device_id in removed_device_ids:
        # Remove from device registry (cascades to entity removal)
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, device_id), entry.entry_id
        )
        if device:
            device_registry.async_update_device(
                device_id=device.id,
                remove_config_entry_id=entry.entry_id,
            )
            LOGGER.debug("Removed device %s from registry", device_id)

        # Cleanup runtime data
        runtime_data.devices.pop(device_id, None)
        runtime_data.known_devices.discard(device_id)


async def _async_update_devices(hass: HomeAssistant, entry: KwiksetConfigEntry) -> None:
    """Check for new or removed devices and update accordingly.

    Implements Silver tier (stale_devices) and Gold tier (dynamic_devices).
    """
    runtime_data = entry.runtime_data

    try:
        assert runtime_data.client.device is not None  # Set after authentication
        api_devices = await runtime_data.client.device.get_devices(
            entry.data[CONF_HOME_ID]
        )
        current_device_ids = {device["deviceid"] for device in api_devices}

        # Handle new devices
        new_device_ids = current_device_ids - runtime_data.known_devices
        if new_device_ids:
            LOGGER.info(
                "Discovered %d new device(s): %s", len(new_device_ids), new_device_ids
            )
            await _async_add_new_devices(hass, entry, new_device_ids, api_devices)

        # Handle removed devices
        removed_device_ids = runtime_data.known_devices - current_device_ids
        if removed_device_ids:
            LOGGER.info(
                "Detected %d removed device(s): %s",
                len(removed_device_ids),
                removed_device_ids,
            )
            await _async_remove_stale_devices(hass, entry, removed_device_ids)

        # Refresh home user list alongside device discovery
        try:
            if runtime_data.client.home_user is not None:
                runtime_data.home_users = await runtime_data.client.home_user.get_users(
                    entry.data[CONF_HOME_ID]
                )
        except Exception:
            LOGGER.debug("Failed to refresh home users", exc_info=True)

    except (TokenExpiredError, Unauthenticated) as err:
        # Discovery runs on a timer, outside any coordinator, so raising
        # ConfigEntryAuthFailed would only be logged. Try the stored password
        # first, then start reauth explicitly (issue #133).
        LOGGER.warning("Authentication failed while checking for devices: %s", err)
        if not await async_relogin_with_stored_password(
            hass, entry, runtime_data.client
        ):
            _create_auth_issue(hass, entry)
            entry.async_start_reauth(hass)
    except (RequestError, KwiksetConnectionError) as err:
        if not runtime_data.device_discovery_failed:
            runtime_data.device_discovery_failed = True
            LOGGER.warning("Unable to check for device changes: %s", err)
    else:
        if runtime_data.device_discovery_failed:
            runtime_data.device_discovery_failed = False
            LOGGER.info("Device discovery recovered")


# =============================================================================
# Options & Device Removal
# =============================================================================


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: KwiksetConfigEntry,
    device_entry: DeviceEntry,
) -> bool:
    """Allow manual device removal from UI.

    Device will be re-added on next discovery if still in Kwikset account.
    """
    return True


# =============================================================================
# Migration
# =============================================================================


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate config entry to current version.

    Migration History:
        v1 → v2: Version bump only.
        v2 → v3: Added CONF_ACCESS_TOKEN field.
        v3 → v4: Moved CONF_REFRESH_INTERVAL to options.
        v4 → v5: Added CONF_ID_TOKEN field for new aiokwikset API.
        v5 → v6: Expanded polling interval range from 15-60s to 30-900s.
    """
    LOGGER.debug("Migrating from version %s", config_entry.version)

    if config_entry.version == 1:
        # v1 → v2: Just a version bump
        hass.config_entries.async_update_entry(config_entry, version=2)

    if config_entry.version == 2:
        data = {**config_entry.data}
        if not data.get(CONF_ACCESS_TOKEN):
            data[CONF_ACCESS_TOKEN] = config_entry.data[CONF_REFRESH_TOKEN]
        hass.config_entries.async_update_entry(config_entry, data=data, version=3)

    if config_entry.version == 3:
        data = {**config_entry.data}
        if not data.get(CONF_REFRESH_INTERVAL):
            data[CONF_REFRESH_INTERVAL] = DEFAULT_REFRESH_INTERVAL
        hass.config_entries.async_update_entry(config_entry, data=data, version=4)

    if config_entry.version == 4:
        # v4 → v5: Add CONF_ID_TOKEN (use access_token as placeholder until refreshed)
        data = {**config_entry.data}
        if not data.get(CONF_ID_TOKEN):
            # Use empty string as placeholder - will be populated on first token refresh
            data[CONF_ID_TOKEN] = ""
        hass.config_entries.async_update_entry(config_entry, data=data, version=5)

    if config_entry.version == 5:
        # v5 → v6: Increase default polling interval from 30s to 900s
        # Migrate users on the old default (30) to the new default (900)
        # Users with custom intervals keep their values
        options = {**config_entry.options}
        if options.get(CONF_REFRESH_INTERVAL) == 30:
            options[CONF_REFRESH_INTERVAL] = DEFAULT_REFRESH_INTERVAL
        hass.config_entries.async_update_entry(config_entry, options=options, version=6)

    LOGGER.info("Migration to version %s successful", config_entry.version)
    return True
