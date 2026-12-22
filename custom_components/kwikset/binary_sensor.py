"""Binary sensors of each Lock."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, override

from aiokwikset import Device

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData
from .entity import KwiksetEntity, async_add_lock_entities

# Read-only: the coordinator does every read
PARALLEL_UPDATES = 0

# The cloud's connectivity texts that mean the Lock is reachable, as 0.8 read them
_CONNECTED: Final = frozenset({"connected", "online", "true"})


def _connected(device: Device) -> bool | None:
    """Return whether the cloud can reach the Lock, or None if it didn't say."""
    if device.connectivity is None:
        return None
    return device.connectivity.casefold() in _CONNECTED


@dataclass(frozen=True, kw_only=True)
class KwiksetBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a binary sensor of a Lock."""

    value_fn: Callable[[Device], bool | None]


BINARY_SENSORS: Final = (
    KwiksetBinarySensorEntityDescription(
        key="connectivity",
        translation_key="connectivity",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_connected,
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
        super().__init__(coordinator, device_id, description.key)

    @callback
    @override
    def _async_update_attrs(self, lock: KwiksetLockData) -> None:
        self._attr_is_on = self.entity_description.value_fn(lock.device)
