"""Binary sensors of each Lock."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, override

from aiokwikset import Device, DoorPosition

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData
from .entity import KwiksetEntity, async_add_lock_entities, is_connected

# Read-only: the coordinator does every read
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class KwiksetBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a binary sensor of a Lock."""

    value_fn: Callable[[Device], bool | None]
    exists_fn: Callable[[Device], bool] = lambda _device: True
    """Return whether the Lock has the sensor, when its entities are first added."""
    available_while_offline: bool = False


def _door_open(device: Device) -> bool | None:
    """Return whether the door is open, or None if its sensor can't tell."""
    match device.door_position:
        case DoorPosition.OPENED:
            return True
        case DoorPosition.CLOSED:
            return False
        case _:
            return None


BINARY_SENSORS: Final = (
    KwiksetBinarySensorEntityDescription(
        key="connectivity",
        translation_key="connectivity",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=is_connected,
        available_while_offline=True,
    ),
    KwiksetBinarySensorEntityDescription(
        key="door",
        translation_key="door",
        device_class=BinarySensorDeviceClass.DOOR,
        value_fn=_door_open,
        # Only a Lock with a door-position sensor reports one
        exists_fn=lambda device: device.door_position is not None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add each Lock's binary sensors, now and as Locks join the Home."""
    coordinator = entry.runtime_data.coordinator
    async_add_lock_entities(
        entry,
        async_add_entities,
        lambda device_id: [
            KwiksetBinarySensor(coordinator, device_id, description)
            for description in BINARY_SENSORS
            if description.exists_fn(coordinator.data.locks[device_id].device)
        ],
    )


class KwiksetBinarySensor(KwiksetEntity, BinarySensorEntity):
    """A binary sensor of a Lock, read from the Home's device list."""

    entity_description: KwiksetBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: KwiksetCoordinator,
        device_id: str,
        description: KwiksetBinarySensorEntityDescription,
    ) -> None:
        """Create the binary sensor ``description`` names for the Lock ``device_id``."""
        self.entity_description = description
        self._available_while_offline = description.available_while_offline
        super().__init__(coordinator, device_id, description.key)

    @callback
    @override
    def _async_update_attrs(self, lock: KwiksetLockData) -> None:
        self._attr_is_on = self.entity_description.value_fn(lock.device)
