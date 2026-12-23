"""The lock event entity of each Lock, fired from its history."""

from typing import Final, override

from aiokwikset import HistoryEvent

from homeassistant.components.event import EventEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData
from .entity import KwiksetEntity, async_add_lock_entities

# Read-only: the coordinator does every read
PARALLEL_UPDATES = 0

# The history's event texts, and the event type each fires
EVENT_TYPES: Final = {"Locked": "locked", "Unlocked": "unlocked", "Jammed": "jammed"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: KwiksetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the lock event entity of each Lock, now and as Locks join the Home."""
    coordinator = entry.runtime_data.coordinator
    async_add_lock_entities(
        entry,
        async_add_entities,
        lambda device_id: [KwiksetLockEvent(coordinator, device_id)],
    )


def _latest(lock: KwiksetLockData) -> HistoryEvent | None:
    """Return the Lock's latest history event, or None if there is none."""
    if lock.history is None or not lock.history.events:
        return None
    return lock.history.events[0]


class KwiksetLockEvent(KwiksetEntity, EventEntity):
    """Fires ``locked``, ``unlocked`` or ``jammed`` for each new event in the history.

    The history is read at setup, on each poll, and shortly after a live update changes
    the Lock status, so a lock at the door fires within seconds. The first history the
    entity sees only marks where it starts: events from before it are not fired.
    """

    _attr_event_types = list(EVENT_TYPES.values())
    _attr_translation_key = "lock_event"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: KwiksetCoordinator, device_id: str) -> None:
        """Create the lock event entity of the Lock ``device_id``."""
        self._seen_history = False
        self._last_event: HistoryEvent | None = None
        super().__init__(coordinator, device_id, "lock_event")

    @callback
    @override
    def _async_update_attrs(self, lock: KwiksetLockData) -> None:
        if lock.history is None:
            return
        latest = _latest(lock)
        if self._seen_history and latest is not None and self._is_new(latest):
            self._async_fire(latest)
        self._seen_history = True
        self._last_event = latest

    def _is_new(self, event: HistoryEvent) -> bool:
        """Return whether ``event`` came after the last event seen.

        Models compare by value, so a history read again with nothing new is not new.
        An older event at the top (the cloud answering from a stale copy) is not either.
        """
        if event == self._last_event:
            return False
        last = self._last_event
        return (
            last is None
            or last.timestamp is None
            or event.timestamp is None
            or event.timestamp >= last.timestamp
        )

    @callback
    def _async_fire(self, event: HistoryEvent) -> None:
        """Fire the event type of a history event, with its details.

        0.8 named the method ``event_type``, which replaced HA's own event type
        attribute; it is ``method`` now.
        """
        if (event_type := EVENT_TYPES.get(event.event or "")) is None:
            return
        self._trigger_event(
            event_type,
            {
                "user": event.user,
                "method": event.event_type,
                "timestamp": (
                    int(event.timestamp.timestamp()) if event.timestamp else None
                ),
                "event_category": event.event_category,
                "device_name": event.device_name,
            },
        )
