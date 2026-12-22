"""The Home coordinator: one per config entry, fed by live updates and a fallback poll.

ADR 0001 explains why there is one coordinator per Home. Live updates are the primary
path: each ``DeviceEvent`` is folded into the Lock it names. The poll is the safety net,
every 15 minutes while live updates are connected and at the user's refresh interval
while they reconnect.
"""

from collections.abc import Mapping, Set as AbstractSet
from dataclasses import dataclass, fields, replace
from datetime import timedelta
import logging
from typing import Final, override

from aiokwikset import (
    ApiError,
    ConnectionState,
    Device,
    DeviceDetails,
    DeviceEvent,
    DeviceOperation,
    HistoryPage,
    KwiksetAuth,
    KwiksetClient,
    KwiksetConnectionError,
    ReauthRequiredError,
    SubscriptionError,
    User,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import (
    CONF_HOME_ID,
    CONF_REFRESH_INTERVAL,
    DEFAULT_REFRESH_INTERVAL,
    DOMAIN,
    MAX_REFRESH_INTERVAL,
    MIN_REFRESH_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

# How often to poll while live updates are connected
CONNECTED_INTERVAL: Final = timedelta(minutes=15)
# How many of a Lock's latest history events to keep
HISTORY_SIZE: Final = 10
# Seconds to wait after a live Lock status change before reading history, so a burst
# of events reads it once
HISTORY_COOLDOWN: Final = 5.0

# The Device fields a DeviceEvent also carries, which a live update may change
_EVENT_FIELDS: Final = tuple(
    sorted(
        (
            {field.name for field in fields(Device)}
            & {field.name for field in fields(DeviceEvent)}
        )
        - {"device_id", "raw"}
    )
)
# Live updates that add or remove a Lock: the Home's device list must be read again
_DEVICE_LIST_CHANGES: Final = frozenset(
    {DeviceOperation.ADD_DEVICE, DeviceOperation.REMOVE_DEVICE}
)


@dataclass(frozen=True, slots=True, kw_only=True)
class KwiksetLockData:
    """What the coordinator knows about one Lock."""

    device: Device
    """The Lock as the Home's device list reports it, with live updates folded in."""
    details: DeviceDetails
    """The Lock's details and settings, as of the last poll."""
    history: HistoryPage | None
    """The Lock's latest history events, or None if they couldn't be read yet."""


@dataclass(frozen=True, slots=True, kw_only=True)
class KwiksetHomeData:
    """Every Lock in the Home, by device ID."""

    locks: Mapping[str, KwiksetLockData]


@dataclass(frozen=True, slots=True, kw_only=True)
class KwiksetRuntimeData:
    """What a loaded entry holds: the client, the account and the Home coordinator."""

    auth: KwiksetAuth
    client: KwiksetClient
    user: User
    coordinator: KwiksetCoordinator


type KwiksetConfigEntry = ConfigEntry[KwiksetRuntimeData]


def refresh_interval(entry: ConfigEntry) -> timedelta:
    """Return the entry's fallback poll interval, held to the limits the form allows.

    0.8 once allowed 15 to 60 seconds, so an old option can sit below today's minimum.
    """
    seconds = int(entry.options.get(CONF_REFRESH_INTERVAL, DEFAULT_REFRESH_INTERVAL))
    return timedelta(
        seconds=min(max(seconds, MIN_REFRESH_INTERVAL), MAX_REFRESH_INTERVAL)
    )


class KwiksetCoordinator(DataUpdateCoordinator[KwiksetHomeData]):
    """Keeps every Lock of one Home up to date."""

    config_entry: KwiksetConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: KwiksetConfigEntry, client: KwiksetClient
    ) -> None:
        """Create the coordinator; nothing is read until the first refresh."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=CONNECTED_INTERVAL,
            always_update=False,
        )
        self.client = client
        self.home_id: str = entry.data[CONF_HOME_ID]
        self._fallback_interval = refresh_interval(entry)
        # Whether live updates dropped since they last connected
        self._push_lost = False
        self._history_pending: set[str] = set()
        self._history_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=HISTORY_COOLDOWN,
            immediate=False,
            function=self._async_refresh_pending_history,
            background=True,
        )

    @override
    async def _async_setup(self) -> None:
        """Start live updates, and follow their connection to set the poll interval."""
        entry = self.config_entry
        entry.async_on_unload(
            self.client.subscriptions.add_state_listener(self._async_connection_changed)
        )
        try:
            unsubscribe = await self.client.subscriptions.subscribe_device(
                self._async_device_event, on_error=self._async_subscription_error
            )
        except ReauthRequiredError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="reauth_required"
            ) from err
        except (KwiksetConnectionError, SubscriptionError) as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        except ApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="api_error",
                translation_placeholders={"error": str(err)},
            ) from err

        async def _async_unsubscribe() -> None:
            """Stop the subscription; the library's handle is not a coroutine type."""
            await unsubscribe()

        entry.async_on_unload(_async_unsubscribe)

    @override
    async def _async_update_data(self) -> KwiksetHomeData:
        """Read every Lock of the Home, with its details and latest history."""
        previous = data.locks if (data := self.data_or_none) is not None else {}
        try:
            home = await self.client.homes.get_devices(self.home_id)
            locks: dict[str, KwiksetLockData] = {}
            for device in home.locks:
                details = await self.client.devices.get(device.device_id)
                old = previous.get(device.device_id)
                history = await self._async_read_history(
                    device.device_id, old.history if old is not None else None
                )
                locks[device.device_id] = KwiksetLockData(
                    device=device, details=details, history=history
                )
        except ReauthRequiredError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="reauth_required"
            ) from err
        except KwiksetConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        except ApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="api_error",
                translation_placeholders={"error": str(err)},
            ) from err
        self._async_remove_stale_devices(locks.keys())
        return KwiksetHomeData(locks=locks)

    async def _async_read_history(
        self, device_id: str, previous: HistoryPage | None
    ) -> HistoryPage | None:
        """Return a Lock's latest history, or ``previous`` if it can't be read now.

        History only feeds entities that can wait for the next read, so a failure here
        doesn't fail the update. A refused sign-in still does.
        """
        try:
            return await self.client.history.get(device_id, top=HISTORY_SIZE)
        except ReauthRequiredError:
            raise
        except (KwiksetConnectionError, ApiError) as err:
            _LOGGER.debug("Could not read the history of %s: %s", device_id, err)
            return previous

    @callback
    def _async_remove_stale_devices(self, device_ids: AbstractSet[str]) -> None:
        """Detach this entry from each Lock device no longer in the Home."""
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(
            registry, self.config_entry.entry_id
        ):
            ids = {value for domain, value in device.identifiers if domain == DOMAIN}
            if ids and not ids & device_ids and self.home_id not in ids:
                _LOGGER.debug("Removing %s, which left the Home", device.name)
                registry.async_remove_device(device.id)

    @callback
    def _async_device_event(self, event: DeviceEvent) -> None:
        """Fold a live update into the Lock it names, and tell the entities."""
        if (data := self.data_or_none) is None:
            return
        lock = data.locks.get(event.device_id)
        if lock is None or event.operation in _DEVICE_LIST_CHANGES:
            # A Lock was added or removed: only the Home's device list has the rest
            self._async_request_refresh_in_background()
            return
        changes = {
            name: value
            for name in _EVENT_FIELDS
            if (value := getattr(event, name)) is not None
        }
        device = replace(lock.device, **changes)
        if device == lock.device:
            return
        if device.lock_status is not lock.device.lock_status:
            self._history_pending.add(event.device_id)
            self._history_debouncer.async_schedule_call()
        self.async_set_updated_data(
            KwiksetHomeData(
                locks={**data.locks, event.device_id: replace(lock, device=device)}
            )
        )

    async def _async_refresh_pending_history(self) -> None:
        """Read the history of each Lock whose Lock status changed live."""
        pending, self._history_pending = self._history_pending, set()
        for device_id in pending:
            if (lock := self.data.locks.get(device_id)) is None:
                continue
            try:
                history = await self._async_read_history(device_id, lock.history)
            except ReauthRequiredError:
                self.config_entry.async_start_reauth(self.hass)
                return
            # Read the data again: a live update may have changed it during the read
            if history == lock.history or device_id not in self.data.locks:
                continue
            current = self.data.locks[device_id]
            self.async_set_updated_data(
                KwiksetHomeData(
                    locks={
                        **self.data.locks,
                        device_id: replace(current, history=history),
                    }
                )
            )

    @callback
    def _async_connection_changed(self, state: ConnectionState) -> None:
        """Poll often while live updates are down, and catch up once they're back."""
        match state:
            case ConnectionState.CONNECTED:
                self.update_interval = CONNECTED_INTERVAL
                if self._push_lost:
                    self._push_lost = False
                    self._async_request_refresh_in_background()
            case ConnectionState.RECONNECTING:
                self._async_live_updates_lost()
            case ConnectionState.AUTH_FAILED:
                self.config_entry.async_start_reauth(self.hass)
            case _:
                pass

    @callback
    def _async_subscription_error(self, err: SubscriptionError) -> None:
        """Poll as if reconnecting: the subscription's updates may have stopped."""
        _LOGGER.debug("Live updates reported an error: %s", err)
        self._async_live_updates_lost()

    @callback
    def _async_live_updates_lost(self) -> None:
        """Switch to the user's poll interval until live updates connect again.

        The refresh now also starts the shorter schedule, which would otherwise wait
        for the 15-minute poll already scheduled.
        """
        if self._push_lost:
            return
        self._push_lost = True
        self.update_interval = self._fallback_interval
        self._async_request_refresh_in_background()

    @callback
    def _async_request_refresh_in_background(self) -> None:
        """Ask for a debounced refresh without waiting for it."""
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), "kwikset refresh"
        )

    @override
    async def async_shutdown(self) -> None:
        """Stop the history debouncer, then the coordinator."""
        self._history_debouncer.async_shutdown()
        await super().async_shutdown()
