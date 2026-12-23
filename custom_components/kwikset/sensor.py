"""Sensors of each Lock, and the Home's Shared user count."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfRatio
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .access_codes import schedule_type_name
from .coordinator import (
    KwiksetConfigEntry,
    KwiksetCoordinator,
    KwiksetHomeData,
    KwiksetLockData,
)
from .entity import (
    KwiksetEntity,
    KwiksetHomeEntity,
    async_add_lock_entities,
    event_epoch,
)

# Read-only: the coordinator does every read
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class KwiksetSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor of a Lock."""

    value_fn: Callable[[KwiksetLockData], str | int | None]
    # Any: attribute values are whatever JSON the state machine holds
    attrs_fn: Callable[[KwiksetLockData], dict[str, Any]] | None = None


def _describe_latest(lock: KwiksetLockData) -> str | None:
    """Return the latest event as 0.8 showed it: ``Locked by Name via Keypad``.

    The English "by" and "via" are 0.8's, kept so automations that read the state
    still match; the event, user and method are the cloud's own text anyway.
    """
    if (event := lock.latest_event) is None or event.event is None:
        return None
    if event.user and event.event_type:
        return f"{event.event} by {event.user} via {event.event_type}"
    if event.user:
        return f"{event.event} by {event.user}"
    return event.event


def _latest_attrs(lock: KwiksetLockData) -> dict[str, Any]:
    """Return the latest event's details, under 0.8's attribute names."""
    event = lock.latest_event
    return {
        "user": event.user if event else None,
        "event_type": event.event_type if event else None,
        "timestamp": event_epoch(event),
        "event_category": event.event_category if event else None,
        "device_name": lock.device.name,
        "total_events": len(lock.history.events) if lock.history else 0,
    }


def _detail_attrs(lock: KwiksetLockData) -> dict[str, Any]:
    """Return the context 0.8 gave each single-detail history sensor."""
    event = lock.latest_event
    return {
        "event": event.event if event else None,
        "user": event.user if event else None,
        "timestamp": event_epoch(event),
    }


def _access_code_attrs(lock: KwiksetLockData) -> dict[str, Any]:
    """Return the Access code records under 0.8's attribute names, PINs left out."""
    return {
        "occupied_slots": list(lock.access_codes),
        "access_codes": [
            {
                "slot": record.slot,
                "name": record.name,
                "source": record.source.value,
                "enabled": record.enabled,
                "schedule_type": schedule_type_name(record.schedule_type),
            }
            for record in lock.access_codes.values()
        ],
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
        value_fn=lambda lock: event.user if (event := lock.latest_event) else None,
        attrs_fn=_detail_attrs,
    ),
    KwiksetSensorEntityDescription(
        key="last_lock_method",
        translation_key="last_lock_method",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda lock: (
            event.event_type if (event := lock.latest_event) else None
        ),
        attrs_fn=_detail_attrs,
    ),
    KwiksetSensorEntityDescription(
        key="last_lock_category",
        translation_key="last_lock_category",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda lock: (
            event.event_category if (event := lock.latest_event) else None
        ),
        attrs_fn=_detail_attrs,
    ),
    KwiksetSensorEntityDescription(
        key="access_code_count",
        translation_key="access_code_count",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda lock: len(lock.access_codes),
        attrs_fn=_access_code_attrs,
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
        # 0.8's unit, in every language, so the count's statistics carry on
        native_unit_of_measurement="users",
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


class KwiksetHomeSensor(KwiksetHomeEntity, SensorEntity):
    """A sensor of the Home, read from the coordinator's data."""

    entity_description: KwiksetHomeSensorEntityDescription

    def __init__(
        self,
        coordinator: KwiksetCoordinator,
        description: KwiksetHomeSensorEntityDescription,
    ) -> None:
        """Create the sensor ``description`` names for the coordinator's Home."""
        self.entity_description = description
        super().__init__(coordinator, description.key)

    @callback
    @override
    def _async_update_attrs(self) -> None:
        self._attr_native_value = self.entity_description.value_fn(
            self.coordinator.data
        )
