"""The base entity every Kwikset entity of a Lock derives from."""

from collections.abc import Awaitable, Callable, Iterable
from typing import Final, override

from aiokwikset import (
    ApiError,
    CommandFailedError,
    CommandsApi,
    Device,
    HistoryEvent,
    KwiksetConnectionError,
    ReauthRequiredError,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData

MANUFACTURER = "Kwikset"

# The cloud's connectivity texts, as 0.8 read them; anything else is unknown
_ONLINE: Final = frozenset({"connected", "online", "true"})
_OFFLINE: Final = frozenset({"disconnected", "offline", "false"})


def is_connected(device: Device) -> bool | None:
    """Return whether the cloud reports the Lock reachable, or None if it can't say."""
    if device.connectivity is None:
        return None
    text = device.connectivity.casefold()
    if text in _ONLINE:
        return True
    if text in _OFFLINE:
        return False
    return None


# How a history event's method is shortened, as the app shows it ("Manual: Locked").
# The texts are the cloud's, as a real Lock sent them (spec open item 3).
_SHORT_METHODS: Final = {
    "Manual (Turn Piece, Key)": "manual",
    "Keypad": "keypad",
    "Mobile ( WiFi, LTE, ETC)": "app",
}
SHORT_METHOD_UNKNOWN: Final = "unknown"


def short_method(event: HistoryEvent) -> str:
    """Return how a history event's Lock was used, shortened: ``manual``, ``app``...

    "Unknown Source", and any text not seen on a real Lock yet, is ``unknown``.
    """
    return _SHORT_METHODS.get(event.event_type or "", SHORT_METHOD_UNKNOWN)


def event_epoch(event: HistoryEvent | None) -> int | None:
    """Return when a history event happened in epoch seconds, as 0.8's attributes did."""
    if event is None or event.timestamp is None:
        return None
    return int(event.timestamp.timestamp())


class KwiksetEntity(CoordinatorEntity[KwiksetCoordinator]):
    """An entity of one Lock, named ``{device_id}_{key}`` as in 0.8."""

    _attr_has_entity_name = True
    # Most entities show what the Lock last reported, which goes stale once it's
    # offline; one that reports the connection itself stays available
    _available_while_offline = False

    def __init__(
        self, coordinator: KwiksetCoordinator, device_id: str, key: str
    ) -> None:
        """Create the entity for the Lock ``device_id``, which the data holds."""
        super().__init__(coordinator)
        self.device_id = device_id
        self._attr_unique_id = f"{device_id}_{key}"
        device = coordinator.data.locks[device_id].device
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer=MANUFACTURER,
            model=device.model_number,
            model_id=device.sku,
            serial_number=device.serial_number,
            sw_version=device.firmware_version,
            name=device.name,
        )
        self._async_update_attrs(coordinator.data.locks[device_id])

    @property
    def lock_data(self) -> KwiksetLockData | None:
        """Return what the coordinator knows about the Lock, or None once it's gone."""
        return self.coordinator.data.locks.get(self.device_id)

    @property
    @override
    def available(self) -> bool:
        """Return whether the Lock's state can be trusted now.

        That needs the last update to have worked, the Home to still list the Lock,
        and (unless the entity reports the connection) the cloud not to report the
        Lock offline: HA's entity-unavailable rule says a last value shown after a
        device went offline is lying.
        """
        if not super().available or (lock := self.lock_data) is None:
            return False
        return self._available_while_offline or is_connected(lock.device) is not False

    @callback
    def _async_update_attrs(self, lock: KwiksetLockData) -> None:
        """Set the entity's state from the Lock's data."""

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Take the Lock's new data, then write the state."""
        if (lock := self.lock_data) is not None:
            self._async_update_attrs(lock)
        super()._handle_coordinator_update()

    async def async_send_command[T](self, command: Awaitable[T]) -> T:
        """Send a command to the Lock, turning a library error into one HA shows."""
        return await async_run_command(
            self.hass, self.coordinator.config_entry, command
        )

    async def async_send_setting[V](
        self,
        set_fn: Callable[[CommandsApi, Device, V], Awaitable[None]],
        apply_fn: Callable[[Device, V], Device],
        value: V,
    ) -> None:
        """Send a setting to the Lock, then show it until the Lock reports one.

        ``set_fn`` sends ``value`` and ``apply_fn`` returns the device as it leaves it.
        """
        # Available, so the Home lists the Lock
        device = self.coordinator.data.locks[self.device_id].device
        await self.async_send_command(
            set_fn(self.coordinator.client.commands, device, value)
        )
        self.coordinator.async_apply_command(device, apply_fn(device, value))


async def async_run_command[T](
    hass: HomeAssistant, entry: KwiksetConfigEntry, command: Awaitable[T]
) -> T:
    """Await a command or access-code message, turning a library error into one HA shows.

    The one mapping for entities and actions. A refused sign-in also starts reauth.
    Nothing is resent: a command that may have reached the Lock must not run twice.
    """
    try:
        return await command
    except CommandFailedError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"reason": err.reason},
        ) from err
    except ReauthRequiredError as err:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="reauth_required"
        ) from err
    except KwiksetConnectionError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err
    except ApiError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="api_error",
            translation_placeholders={"error": str(err)},
        ) from err


class KwiksetHomeEntity(CoordinatorEntity[KwiksetCoordinator]):
    """An entity of the Home, on a device of its own, named ``{home_id}_{key}`` as in 0.8.

    0.8 put the Home's entities on one of its Locks; the Home's own device keeps them
    when that Lock leaves. The coordinator never removes it as a stale Lock.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: KwiksetCoordinator, key: str) -> None:
        """Create the entity ``key`` of the coordinator's Home."""
        super().__init__(coordinator)
        home_id = coordinator.home_id
        self._attr_unique_id = f"{home_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, home_id)},
            manufacturer=MANUFACTURER,
            name=coordinator.config_entry.title,
            entry_type=DeviceEntryType.SERVICE,
        )
        self._async_update_attrs()

    @callback
    def _async_update_attrs(self) -> None:
        """Set the entity's state from the Home's data."""

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Take the Home's new data, then write the state."""
        self._async_update_attrs()
        super()._handle_coordinator_update()


@callback
def async_add_lock_entities(
    entry: KwiksetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    build: Callable[[str], Iterable[Entity]],
) -> None:
    """Add a platform's entities for each Lock now, and for each Lock that joins later.

    ``build`` returns the entities of one Lock, by device ID. A Lock that leaves and
    comes back is added again, since leaving removes its device and entities.
    """
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def _async_add_new_locks() -> None:
        current = coordinator.data.locks.keys()
        known.intersection_update(current)
        if new := current - known:
            known.update(new)
            async_add_entities(
                entity for device_id in sorted(new) for entity in build(device_id)
            )

    _async_add_new_locks()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_locks))
