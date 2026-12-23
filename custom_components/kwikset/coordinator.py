"""The Home coordinator: one per config entry, fed by live updates and a fallback poll.

ADR 0001 explains why there is one coordinator per Home. Live updates are the primary
path: each ``DeviceEvent`` is folded into the Lock it names. The poll is the safety net,
every 15 minutes while live updates are connected and at the user's refresh interval
while they reconnect.
"""

from collections.abc import Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass, fields, replace
from datetime import timedelta
import logging
from typing import Any, Final, override

from aiokwikset import (
    ApiError,
    ConnectionState,
    Device,
    DeviceDetails,
    DeviceEvent,
    DeviceOperation,
    HistoryEvent,
    HistoryPage,
    HomeEvent,
    KwiksetAuth,
    KwiksetClient,
    KwiksetConnectionError,
    KwiksetError,
    LockMqResponse,
    MqttCommandType,
    ReauthRequiredError,
    SharedUser,
    SubscriptionError,
    Unsubscribe,
    User,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .access_codes import AccessCodeRecord, AccessCodeStore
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
# Seconds after reading the Shared users for a live sharing change before reading them
# again, so a burst of changes reads them at most twice
SHARED_USERS_COOLDOWN: Final = 2.0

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


@dataclass(frozen=True, slots=True, kw_only=True)
class KwiksetLockData:
    """What the coordinator knows about one Lock."""

    device: Device
    """The Lock as the Home's device list reports it, with live updates folded in."""
    details: DeviceDetails | None
    """The Lock's details and settings, as of the last poll that read them, or None."""
    history: HistoryPage | None
    """The Lock's latest history events, or None if they couldn't be read yet."""
    access_codes: Mapping[int, AccessCodeRecord]
    """The Lock's Access code records, by Slot."""

    @property
    def latest_event(self) -> HistoryEvent | None:
        """Return the Lock's latest history event, or None if there is none yet."""
        if self.history is None or not self.history.events:
            return None
        return self.history.events[0]


@dataclass(frozen=True, slots=True, kw_only=True)
class KwiksetHomeData:
    """Every Lock in the Home, by device ID, and the Home's Shared users."""

    locks: Mapping[str, KwiksetLockData]
    shared_users: Sequence[SharedUser] | None
    """The Home's Shared users, or None if they couldn't be read yet."""


@dataclass(frozen=True, slots=True, kw_only=True)
class KwiksetRuntimeData:
    """What a loaded entry holds: the client, the account and the Home coordinator."""

    auth: KwiksetAuth
    client: KwiksetClient
    user: User
    coordinator: KwiksetCoordinator


type KwiksetConfigEntry = ConfigEntry[KwiksetRuntimeData]


def _update_error(err: KwiksetError) -> HomeAssistantError:
    """Return what the coordinator raises for a library error: the one mapping."""
    if isinstance(err, ReauthRequiredError):
        return ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="reauth_required"
        )
    if isinstance(err, KwiksetConnectionError):
        return UpdateFailedUnreachable(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        )
    return UpdateFailed(
        translation_domain=DOMAIN,
        translation_key="api_error",
        translation_placeholders={"error": str(err)},
    )


def _found_slot(event: DeviceEvent) -> int | None:
    """Return the Slot a successful sync event reports a code in, or None.

    The Lock's answer to a delete names the Slot it just emptied.
    """
    crc = event.single_access_code_crc
    response = event.lock_mq_response
    if crc is None or (
        response is not None and response.command is MqttCommandType.DELETE_ACCESS_CODE
    ):
        return None
    return crc.slot


@dataclass(frozen=True, slots=True, kw_only=True)
class _FailedSync:
    """A message the Lock reported it failed to apply."""

    sync_token: str
    """The message's sync token; empty if the Lock's answer named none."""
    message: bytes
    """The message as sent, which the Lock's answer repeats."""
    reason: str
    """Why it failed, as the cloud says, such as ``TIMEOUT``."""

    @property
    def deleted_slot(self) -> int | None:
        """Return the Slot a failed delete was for, or None if it wasn't a delete.

        A delete's message is the TLV8 record ``05 01 <slot>``.
        """
        if len(self.message) == _DELETE_SIZE and self.message[:2] == _DELETE_RECORD:
            return self.message[2]
        return None


# The record type and length that start a delete's message
_DELETE_RECORD: Final = bytes((0x05, 0x01))
_DELETE_SIZE: Final = 3


def _failed_sync(event: DeviceEvent) -> _FailedSync | None:
    """Return the message a sync event reports failed, or None if it reports no failure.

    The Lock answers a failed message with ``<sync token>,<message hex>`` and no
    status, which the library (as the app) reads as malformed, keeping no sync token.
    So the answer is read from the event's raw text here.
    """
    if event.sync_succeeded is not False:
        return None
    answer = event.raw.get("lockmqresponse")
    token, _, rest = answer.partition(",") if isinstance(answer, str) else ("", "", "")
    try:
        message = bytes.fromhex(rest.partition(",")[0])
    except ValueError:
        message = b""
    return _FailedSync(
        sync_token=token, message=message, reason=event.failure_reason or "unknown"
    )


def kwikset_identifier(device: dr.BaseDeviceEntry | None) -> str | None:
    """Return a registry device's Kwikset identifier (a Lock's or a Home's), or None."""
    if device is None:
        return None
    return next(
        (value for domain, value in device.identifiers if domain == DOMAIN), None
    )


def _reconnecting_interval(entry: ConfigEntry) -> timedelta:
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
        self,
        hass: HomeAssistant,
        entry: KwiksetConfigEntry,
        client: KwiksetClient,
        access_codes: AccessCodeStore,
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
        self.access_codes = access_codes
        self.home_id: str = entry.data[CONF_HOME_ID]
        self._reconnecting_interval = _reconnecting_interval(entry)
        # Whether live updates dropped since they last connected
        self._live_updates_lost = False
        self._history_pending: set[str] = set()
        self._history_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=HISTORY_COOLDOWN,
            immediate=False,
            function=self._async_start_history_read,
        )
        self._shared_users_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=SHARED_USERS_COOLDOWN,
            immediate=True,
            function=self._async_start_shared_users_read,
        )
        # HA doesn't unload entries when it stops, so the shutdown on unload would
        # never run; a refresh started later would read on the session HA closes last
        entry.async_on_unload(
            hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._async_stop)
        )

    @override
    async def _async_setup(self) -> None:
        """Start live updates, and follow their connection to set the poll interval.

        The Locks' updates, and the Homes', which bring sharing changes. Account updates
        (``subscribe_user``) are left out: they name no Home or Lock, and on a real
        account an invite and a removal brought only Home updates.
        """
        entry = self.config_entry
        entry.async_on_unload(
            self.client.subscriptions.add_state_listener(self._async_connection_changed)
        )
        subscriptions = self.client.subscriptions
        on_error = self._async_subscription_error
        try:
            # Each stops on unload as soon as it starts, also if the next one fails
            self._async_stop_on_unload(
                await subscriptions.subscribe_device(
                    self._async_device_event, on_error=on_error
                )
            )
            self._async_stop_on_unload(
                await subscriptions.subscribe_home(
                    self._async_home_event, on_error=on_error
                )
            )
        except (
            ApiError,
            KwiksetConnectionError,
            ReauthRequiredError,
            SubscriptionError,
        ) as err:
            raise _update_error(err) from err

    @callback
    def _async_stop_on_unload(self, unsubscribe: Unsubscribe) -> None:
        """Stop a subscription when the entry unloads, or when its setup fails."""

        async def _async_unsubscribe() -> None:
            """Stop the subscription; the library's handle is not a coroutine type."""
            await unsubscribe()

        self.config_entry.async_on_unload(_async_unsubscribe)

    @override
    async def _async_update_data(self) -> KwiksetHomeData:
        """Read every Lock of the Home, with its details and latest history."""
        data = self.data_or_none
        previous = data.locks if data is not None else {}
        try:
            home = await self.client.homes.get_devices(self.home_id)
            locks: dict[str, KwiksetLockData] = {}
            for device in home.locks:
                old = previous.get(device.device_id)
                details = await self._async_read_details(
                    device.device_id, old.details if old is not None else None
                )
                history = await self._async_read_history(
                    device.device_id, old.history if old is not None else None
                )
                locks[device.device_id] = KwiksetLockData(
                    device=device,
                    details=details,
                    history=history,
                    access_codes=self.access_codes.records(device.device_id),
                )
            shared_users = await self._async_read_shared_users()
        except (ApiError, KwiksetConnectionError, ReauthRequiredError) as err:
            raise _update_error(err) from err
        if shared_users is None and data is not None:
            shared_users = data.shared_users
        self._async_remove_stale_devices(locks.keys())
        for device_id, lock in locks.items():
            if (old := previous.get(device_id)) is not None:
                self._async_update_device_info(old.device, lock.device)
        return KwiksetHomeData(locks=locks, shared_users=shared_users)

    async def _async_read_shared_users(self) -> Sequence[SharedUser] | None:
        """Return the Home's Shared users, or None if they can't be read now.

        Only the Shared user count needs them, so a failure here doesn't fail the
        update; the cloud may also refuse the list to someone who isn't the owner.
        A refused sign-in still raises.
        """
        try:
            return await self.client.homes.list_shared_users(self.home_id)
        except (KwiksetConnectionError, ApiError) as err:
            _LOGGER.debug("Could not read the Shared users: %s", err)
            return None

    async def async_refresh_shared_users(self) -> None:
        """Read the Home's Shared users again, and tell the entities if they changed.

        After an action changed them, or a live update said they changed. A read that
        fails changes nothing: another read may have shown a newer list meanwhile. A
        refused sign-in starts reauth, which reloads the entry and reads them again.
        """
        try:
            shared_users = await self._async_read_shared_users()
        except ReauthRequiredError:
            self.config_entry.async_start_reauth(self.hass)
            return
        if shared_users is not None:
            self.async_set_shared_users(shared_users)

    @callback
    def async_set_shared_users(self, shared_users: Sequence[SharedUser] | None) -> None:
        """Replace the Home's Shared users, and tell the entities if they changed."""
        if shared_users == self.data.shared_users:
            return
        self.async_set_updated_data(replace(self.data, shared_users=shared_users))

    @callback
    def _async_home_event(self, event: HomeEvent) -> None:
        """Read the Shared users again after a change on this Home or its sharing.

        The subscription covers every Home of the account; another Home's is ignored.
        """
        if event.home_id is not None and event.home_id != self.home_id:
            return
        self._shared_users_debouncer.async_schedule_call()

    @callback
    def _async_start_shared_users_read(self) -> None:
        """Read the Shared users as entry work, which unloading cancels."""
        self.config_entry.async_create_background_task(
            self.hass, self.async_refresh_shared_users(), "kwikset shared users"
        )

    async def _async_read_details(
        self, device_id: str, previous: DeviceDetails | None
    ) -> DeviceDetails | None:
        """Return a Lock's details, or ``previous`` if they can't be read now.

        Only diagnostics show them, so a failure here doesn't fail the update. A
        refused sign-in still does.
        """
        try:
            return await self.client.devices.get(device_id)
        except (KwiksetConnectionError, ApiError) as err:
            _LOGGER.debug("Could not read the details of %s: %s", device_id, err)
            return previous

    async def _async_read_history(
        self, device_id: str, previous: HistoryPage | None
    ) -> HistoryPage | None:
        """Return a Lock's latest history, or ``previous`` if it can't be read now.

        History only feeds entities that can wait for the next read, so a failure here
        doesn't fail the update. A refused sign-in still does.
        """
        try:
            return await self.client.history.get(device_id, top=HISTORY_SIZE)
        except (KwiksetConnectionError, ApiError) as err:
            _LOGGER.debug("Could not read the history of %s: %s", device_id, err)
            return previous

    @callback
    def _async_remove_stale_devices(self, device_ids: AbstractSet[str]) -> None:
        """Remove each of this entry's Lock devices the Home no longer lists.

        The Home's own device, which holds the Home's entities, stays.

        An empty list removes nothing: losing every Lock (and its entity settings) to
        one bad answer costs more than keeping a Lock that really left, which the user
        can then delete by hand.
        """
        if not device_ids:
            return
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(
            registry, self.config_entry.entry_id
        ):
            kwikset_id = kwikset_identifier(device)
            if kwikset_id is not None and kwikset_id not in device_ids | {self.home_id}:
                _LOGGER.debug("Removing %s, which left the Home", device.name)
                registry.async_remove_device(device.id)

    @callback
    def _async_device_event(self, event: DeviceEvent) -> None:
        """Fold a live update into the Lock it names, and tell the entities."""
        if (data := self.data_or_none) is None:
            return
        lock = data.locks.get(event.device_id)
        if lock is None:
            # The subscription covers every Home of the account: an unknown Lock is
            # another Home's, unless it was just added, which only the list can tell
            if event.operation is DeviceOperation.ADD_DEVICE:
                self._async_refresh_in_background()
            return
        if event.operation is DeviceOperation.REMOVE_DEVICE:
            self._async_refresh_in_background()
            return
        if (failed := _failed_sync(event)) is not None:
            self._async_sync_failed(lock.device, failed)
        else:
            # The Lock's answer to a create names the Slot it stored the code in.
            # Placed first, so a CRC in the same event finds that Slot taken
            if (response := event.lock_mq_response) is not None:
                self._async_slot_reported(event.device_id, response)
            # A code created in the app arrives as the Slot the Lock reports for it
            if (slot := _found_slot(event)) is not None:
                self.access_codes.async_discover(event.device_id, slot)
        # Any: each value has its Device field's type, named at runtime
        changes: dict[str, Any] = {
            name: value
            for name in _EVENT_FIELDS
            if (value := getattr(event, name)) is not None
        }
        # One write for the device and its records, so entities update once
        self._async_set_lock(
            replace(
                lock,
                device=replace(lock.device, **changes),
                access_codes=self.access_codes.records(event.device_id),
            )
        )

    @callback
    def _lock(self, device_id: str) -> KwiksetLockData | None:
        """Return what the coordinator knows about a Lock now, or None."""
        if (data := self.data_or_none) is None:
            return None
        return data.locks.get(device_id)

    @callback
    def _async_set_lock(self, lock: KwiksetLockData) -> None:
        """Replace a Lock's data, and tell the entities if it changed.

        Every change between polls comes through here: live updates, a command's
        change by way of ``async_apply_command`` (which then shows until a live update
        or the next poll reports what the cloud has), Access code records and history.
        Private, so nothing outside the coordinator replaces a whole Lock: a copy taken
        before an await would undo the live updates that arrived during it. A change
        of Lock status reads the Lock's history soon after.
        """
        device = lock.device
        if (data := self.data_or_none) is None or (
            old := data.locks.get(device.device_id)
        ) is None:
            return
        if lock == old:
            return
        if device.lock_status is not old.device.lock_status:
            self._history_pending.add(device.device_id)
            self._history_debouncer.async_schedule_call()
        self._async_update_device_info(old.device, device)
        self.async_set_updated_data(
            replace(data, locks={**data.locks, device.device_id: lock})
        )

    @callback
    def _async_set_device(self, device: Device) -> None:
        """Replace a Lock's device, and tell the entities if it changed."""
        if (lock := self._lock(device.device_id)) is not None:
            self._async_set_lock(replace(lock, device=device))

    @callback
    def _async_update_device_info(self, old: Device, device: Device) -> None:
        """Show a Lock's new name or firmware on its device, if either changed.

        The entities set the device's info only when they're added. A name the user
        gave the device stays, since the registry keeps it apart.
        """
        if (device.name, device.firmware_version) == (old.name, old.firmware_version):
            return
        registry = dr.async_get(self.hass)
        if (
            entry := registry.async_get_device_by_identifier(
                (DOMAIN, device.device_id), self.config_entry.entry_id
            )
        ) is not None:
            registry.async_update_device(
                entry.id, name=device.name, sw_version=device.firmware_version
            )

    @callback
    def async_apply_command(self, before: Device, after: Device) -> None:
        """Show a command's change on the Lock as it is now.

        ``before`` is the device the command was built from and ``after`` the same
        device as the command leaves it. Only the fields they differ in are applied,
        so a live update that arrived while the command was out stays.
        """
        if (lock := self._lock(before.device_id)) is None:
            return
        # Any: each value has its Device field's type, named at runtime
        changes: dict[str, Any] = {
            field.name: value
            for field in fields(Device)
            if (value := getattr(after, field.name)) != getattr(before, field.name)
        }
        self._async_set_device(replace(lock.device, **changes))

    @callback
    def _async_sync_failed(self, device: Device, failed: _FailedSync) -> None:
        """Correct the records after a message the Lock failed to apply.

        A failed create is no code on the Lock, so its record goes; after a failed
        delete the code is still there, so its Slot is recorded again, without its
        PIN.
        """
        device_id = device.device_id
        if failed.sync_token and self.access_codes.async_create_failed(
            device_id, failed.sync_token
        ):
            _LOGGER.warning(
                "%s did not store an Access code it was sent (%s); create it again",
                device.name,
                failed.reason,
            )
            return
        if (slot := failed.deleted_slot) is not None:
            _LOGGER.warning(
                "%s did not delete the Access code in Slot %s (%s); it is still on"
                " the lock",
                device.name,
                slot,
                failed.reason,
            )
            self.access_codes.async_discover(device_id, slot)
            return
        _LOGGER.warning(
            "%s did not apply an Access code change (%s)", device.name, failed.reason
        )

    @callback
    def _async_slot_reported(self, device_id: str, response: LockMqResponse) -> None:
        """Move a created code to the Slot the Lock answered with."""
        if (
            response.command is MqttCommandType.SET_ACCESS_CODE
            and response.slot is not None
            and response.sync_token
        ):
            self.access_codes.async_slot_reported(
                device_id, response.sync_token, response.slot
            )

    async def async_save_access_code(
        self, device_id: str, record: AccessCodeRecord
    ) -> AccessCodeRecord:
        """Keep a Lock's record, show it on its entities, and return it as kept."""
        kept = await self.access_codes.async_save_record(device_id, record)
        self.async_update_access_codes(device_id)
        return kept

    async def async_remove_access_code(self, device_id: str, slot: int) -> None:
        """Drop the record in a Lock's Slot, and show it on its entities."""
        await self.access_codes.async_remove_record(device_id, slot)
        self.async_update_access_codes(device_id)

    @callback
    def async_update_access_codes(self, device_id: str) -> None:
        """Take a Lock's Access code records from the store, and tell the entities."""
        if (lock := self._lock(device_id)) is not None:
            self._async_set_lock(
                replace(lock, access_codes=self.access_codes.records(device_id))
            )

    @callback
    def _async_start_history_read(self) -> None:
        """Read pending history as entry work, which unloading cancels."""
        self.config_entry.async_create_background_task(
            self.hass, self._async_refresh_pending_history(), "kwikset history"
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
                # Reauth reloads the entry, which reads every Lock's history again
                self.config_entry.async_start_reauth(self.hass)
                return
            # Read the Lock again: a live update or a poll may have changed it during
            # the read
            if (current := self._lock(device_id)) is not None:
                self._async_set_lock(replace(current, history=history))

    @callback
    def _async_connection_changed(self, state: ConnectionState) -> None:
        """Poll often while live updates are down, and catch up once they're back."""
        match state:
            case ConnectionState.CONNECTED:
                self.update_interval = CONNECTED_INTERVAL
                if self._live_updates_lost:
                    self._live_updates_lost = False
                    self._async_refresh_in_background()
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
        if self._live_updates_lost:
            return
        self._live_updates_lost = True
        self.update_interval = self._reconnecting_interval
        self._async_refresh_in_background()

    @callback
    def _async_refresh_in_background(self) -> None:
        """Refresh without waiting for it.

        Not async_request_refresh: inside its cooldown it only schedules the refresh,
        and the next live update (async_set_updated_data) cancels that.
        """
        self.config_entry.async_create_background_task(
            self.hass, self.async_refresh(), "kwikset refresh"
        )

    async def _async_stop(self, _: Event) -> None:
        """Shut down when HA stops; the shutdown again on unload does nothing more."""
        await self.async_shutdown()

    @override
    async def async_shutdown(self) -> None:
        """Stop the debouncers, then the coordinator."""
        self._history_debouncer.async_shutdown()
        self._shared_users_debouncer.async_shutdown()
        await super().async_shutdown()
