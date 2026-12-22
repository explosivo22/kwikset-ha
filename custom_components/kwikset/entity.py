"""The base entity every Kwikset entity of a Lock derives from."""

from collections.abc import Awaitable, Callable, Iterable
from typing import override

from aiokwikset import (
    ApiError,
    CommandFailedError,
    KwiksetConnectionError,
    ReauthRequiredError,
)

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData

MANUFACTURER = "Kwikset"


class KwiksetEntity(CoordinatorEntity[KwiksetCoordinator]):
    """An entity of one Lock, named ``{device_id}_{key}`` as in 0.8."""

    _attr_has_entity_name = True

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
        """Return whether the last update worked and the Home still has the Lock."""
        return super().available and self.lock_data is not None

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

    async def async_send_command(
        self, command: Callable[[str], Awaitable[None]]
    ) -> None:
        """Send a command to the Lock, turning a library error into one HA shows.

        A refused sign-in also starts reauth. Nothing is resent: a command that may
        have reached the Lock must not run twice.
        """
        try:
            await command(self.device_id)
        except CommandFailedError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"reason": err.reason},
            ) from err
        except ReauthRequiredError as err:
            self.coordinator.config_entry.async_start_reauth(self.hass)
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
