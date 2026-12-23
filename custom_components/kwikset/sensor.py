"""Sensors of each Lock, and the Home's Shared user count."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, override

from aiokwikset import HistoryEvent

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfRatio
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import (
    KwiksetConfigEntry,
    KwiksetCoordinator,
    KwiksetHomeData,
    KwiksetLockData,
)
from .entity import MANUFACTURER, KwiksetEntity, async_add_lock_entities

# Read-only: the coordinator does every read
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class KwiksetSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor of a Lock."""

    value_fn: Callable[[KwiksetLockData], str | int | None]
    # Any: attribute values are whatever JSON the state machine holds
    attrs_fn: Callable[[KwiksetLockData], dict[str, Any]] | None = None


def _latest(lock: KwiksetLockData) -> HistoryEvent | None:
    """Return the Lock's latest history event, or None if there is none yet."""
    if lock.history is None or not lock.history.events:
        return None
    return lock.history.events[0]


def _epoch(event: HistoryEvent | None) -> int | None:
    """Return when an event happened in epoch seconds, as 0.8's attributes did."""
    if event is None or event.timestamp is None:
        return None
    return int(event.timestamp.timestamp())


def _describe_latest(lock: KwiksetLockData) -> str | None:
    """Return the latest event as 0.8 showed it: ``Locked by Name via Keypad``."""
    if (event := _latest(lock)) is None or event.event is None:
        return None
    if event.user and event.event_type:
        return f"{event.event} by {event.user} via {event.event_type}"
    if event.user:
        return f"{event.event} by {event.user}"
    return event.event


def _latest_attrs(lock: KwiksetLockData) -> dict[str, Any]:
    """Return the latest event's details, under 0.8's attribute names."""
    event = _latest(lock)
    return {
        "user": event.user if event else None,
        "event_type": event.event_type if event else None,
        "timestamp": _epoch(event),
        "event_category": event.event_category if event else None,
        "device_name": lock.device.name,
        "total_events": len(lock.history.events) if lock.history else 0,
    }


def _detail_attrs(lock: KwiksetLockData) -> dict[str, Any]:
    """Return the context 0.8 gave each single-detail history sensor."""
    event = _latest(lock)
    return {
        "event": event.event if event else None,
        "user": event.user if event else None,
        "timestamp": _epoch(event),
    }


SENSORS: Final = (
    KwiksetSensorEntityDescription(
        key="battery",
        translation_key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda lock: lock.device.battery_percentage,
    ),
    KwiksetSensorEntityDescription(
        key="last_lock_event",
        translation_key="last_lock_event",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_describe_latest,
        attrs_fn=_latest_attrs,
    ),
    KwiksetSensorEntityDescription(
        key="last_lock_user",
        translation_key="last_lock_user",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda lock: event.user if (event := _latest(lock)) else None,
        attrs_fn=_detail_attrs,
    ),
    KwiksetSensorEntityDescription(
        key="last_lock_method",
        translation_key="last_lock_method",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda lock: event.event_type if (event := _latest(lock)) else None,
        attrs_fn=_detail_attrs,
    ),
    KwiksetSensorEntityDescription(
        key="last_lock_category",
        translation_key="last_lock_category",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda lock: (
            event.event_category if (event := _latest(lock)) else None
        ),
        attrs_fn=_detail_attrs,
    ),
    KwiksetSensorEntityDescription(
        key="access_code_count",
        translation_key="access_code_count",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Unknown until slice 5 keeps the Access code records it counts
        value_fn=lambda lock: None,
    ),
)


@dataclass(frozen=True, kw_only=True)
class KwiksetHomeSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor of the Home."""

    value_fn: Callable[[KwiksetHomeData], int | None]


HOME_SENSORS: Final = (
    KwiksetHomeSensorEntityDescription(
        # The key 0.8 used; it counts Shared users
        key="home_user_count",
        translation_key="home_user_count",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (
            len(data.shared_users) if data.shared_users is not None else None
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the Home's sensors, and each Lock's, now and as Locks join the Home."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        KwiksetHomeSensor(coordinator, description) for description in HOME_SENSORS
    )
    async_add_lock_entities(
        entry,
        async_add_entities,
        lambda device_id: [
            KwiksetSensor(coordinator, device_id, description)
            for description in SENSORS
        ],
    )


class KwiksetSensor(KwiksetEntity, SensorEntity):
    """A sensor of a Lock, read from the coordinator's data."""

    entity_description: KwiksetSensorEntityDescription

    def __init__(
        self,
        coordinator: KwiksetCoordinator,
        device_id: str,
        description: KwiksetSensorEntityDescription,
    ) -> None:
        """Create the sensor ``description`` names for the Lock ``device_id``."""
        self.entity_description = description
        super().__init__(coordinator, device_id, description.key)

    @callback
    @override
    def _async_update_attrs(self, lock: KwiksetLockData) -> None:
        description = self.entity_description
        self._attr_native_value = description.value_fn(lock)
        if description.attrs_fn is not None:
            self._attr_extra_state_attributes = description.attrs_fn(lock)


class KwiksetHomeSensor(CoordinatorEntity[KwiksetCoordinator], SensorEntity):
    """A sensor of the Home, on a device of its own, named ``{home_id}_{key}`` as in 0.8.

    0.8 put it on one of the Home's Locks; its own device keeps it when that Lock
    leaves.
    """

    _attr_has_entity_name = True
    entity_description: KwiksetHomeSensorEntityDescription

    def __init__(
        self,
        coordinator: KwiksetCoordinator,
        description: KwiksetHomeSensorEntityDescription,
    ) -> None:
        """Create the sensor ``description`` names for the coordinator's Home."""
        super().__init__(coordinator)
        self.entity_description = description
        home_id = coordinator.home_id
        self._attr_unique_id = f"{home_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, home_id)},
            manufacturer=MANUFACTURER,
            name=coordinator.config_entry.title,
            entry_type=DeviceEntryType.SERVICE,
        )
        self._attr_native_value = description.value_fn(coordinator.data)

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Take the Home's new data, then write the state."""
        self._attr_native_value = self.entity_description.value_fn(
            self.coordinator.data
        )
        super()._handle_coordinator_update()
