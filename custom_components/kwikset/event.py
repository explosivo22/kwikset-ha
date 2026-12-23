"""The lock event entity of each Lock, fired from its history."""

from collections.abc import Sequence
from typing import Final, override

from aiokwikset import HistoryEvent

from homeassistant.components.event import EventEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData
from .entity import KwiksetEntity, async_add_lock_entities, event_epoch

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


class KwiksetLockEvent(KwiksetEntity, EventEntity):
    """Fires ``locked``, ``unlocked`` or ``jammed`` for each new event in the history.

    The history is read at setup, on each poll, and shortly after a live update changes
    the Lock status, so a lock at the door fires within seconds. The first history the
    entity sees only marks where it starts: events from before it are not fired. Each
    read fires the events newer than the last one seen, oldest first.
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
        if not self._seen_history:
            self._seen_history = True
            self._last_event = lock.latest_event
            return
        new = self._new_events(lock.history.events)
        if not new:
            return
        self._last_event = new[0]
        # Write each event but the newest, which the coordinator update writes
        for event in reversed(new[1:]):
            if self._async_fire(event):
                self.async_write_ha_state()
        self._async_fire(new[0])

    def _new_events(self, events: Sequence[HistoryEvent]) -> list[HistoryEvent]:
        """Return the events, newest first, that came after the last one seen.

        Models compare by value, so the last event seen marks where the new ones stop.
        An event older than it (the cloud answering from a stale copy) does too.
        """
        last = self._last_event
        new: list[HistoryEvent] = []
        for event in events:
            if event == last or (
                last is not None
                and last.timestamp is not None
                and event.timestamp is not None
                and event.timestamp < last.timestamp
            ):
                break
            new.append(event)
        return new

    @callback
    def _async_fire(self, event: HistoryEvent) -> bool:
        """Fire the event type of a history event, with its details.

        Returns whether it fired: events other than a lock, unlock or jam don't. 0.8
        named the method ``event_type``, which replaced HA's own event type attribute;
        it is ``method`` now.
        """
        if (event_type := EVENT_TYPES.get(event.event or "")) is None:
            return False
        self._trigger_event(
            event_type,
            {
                "user": event.user,
                "method": event.event_type,
                "timestamp": event_epoch(event),
                "event_category": event.event_category,
                "device_name": event.device_name,
            },
        )
        return True
