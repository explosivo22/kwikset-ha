"""The lock event entity of each Lock, fired from its history."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final, override

from aiokwikset import HistoryEvent

from homeassistant.components.event import EventEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, KwiksetLockData
from .entity import KwiksetEntity, async_add_lock_entities, event_epoch, short_method

# Read-only: the coordinator does every read
PARALLEL_UPDATES = 0

# The history's event texts, and the event type each fires
EVENT_TYPES: Final = {"Locked": "locked", "Unlocked": "unlocked", "Jammed": "jammed"}
# How far before the oldest event of the reads so far a late event can still be new:
# the cloud listed a real Lock's lock a second after the unlock above it
LATE_EVENT: Final = timedelta(minutes=1)
# What tells two history events apart: their time, event, method, category and lse code
type _EventKey = tuple[datetime | None, str | None, str | None, str | None, str | None]
# Sorts before any real event
_EPOCH: Final = dt_util.utc_from_timestamp(0)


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
    later read fires the events no earlier read held, oldest first.

    The cloud lists the history newest first, but not strictly: a real Lock's list
    held a lock one second after the unlock listed above it (spec open item 3). So an
    event is new when no earlier read held it, wherever it sits in the list, unless it
    is older than every event of the reads before, by more than ``LATE_EVENT`` (a
    stale copy of the history). A stale copy reaching back past the first read can
    still fire an event from within that minute before it; the cloud has not been
    seen to serve one.

    An event is known by when it happened and what happened (its time, event, method,
    category and lse code), not by the names it carries: a Lock or Access code renamed
    in the app may rename its past events, which must not fire again.
    """

    _attr_event_types = list(EVENT_TYPES.values())
    _attr_translation_key = "lock_event"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: KwiksetCoordinator, device_id: str) -> None:
        """Create the lock event entity of the Lock ``device_id``."""
        self._seen_history = False
        # Events read so far, as far back as the floor
        self._seen: set[_EventKey] = set()
        # The oldest time every read so far reached
        self._floor: datetime | None = None
        super().__init__(coordinator, device_id, "lock_event")

    @callback
    @override
    def _async_update_attrs(self, lock: KwiksetLockData) -> None:
        if lock.history is None:
            return
        events = lock.history.events
        if self._seen_history:
            new = self._new_events(events)
        else:
            new = []
            self._seen_history = True
            if not any(event.timestamp is not None for event in events):
                # No history to start from: events from before setup are stale
                self._floor = dt_util.utcnow()
        self._remember(events)
        if not new:
            return
        # Write each event but the newest, which the coordinator update writes
        for event in new[:-1]:
            if self._async_fire(event):
                self.async_write_ha_state()
        self._async_fire(new[-1])

    def _new_events(self, events: Sequence[HistoryEvent]) -> list[HistoryEvent]:
        """Return the events no earlier read held, oldest first.

        An untimed event sorts after the timed ones, keeping the cloud's order.
        """
        new = [
            event
            for event in reversed(events)
            if _key(event) not in self._seen and not self._is_stale(event.timestamp)
        ]
        return sorted(
            new, key=lambda event: (event.timestamp is None, event.timestamp or _EPOCH)
        )

    def _remember(self, events: Sequence[HistoryEvent]) -> None:
        """Add a read's events to those seen, and forget the ones no read needs.

        Those are the events too old to be new, and the untimed events this read no
        longer holds, so the set stays about one read long.
        """
        current = {_key(event) for event in events}
        times = [event.timestamp for event in events if event.timestamp is not None]
        if times:
            oldest = min(times)
            self._floor = oldest if self._floor is None else max(self._floor, oldest)
        self._seen = {
            key
            for key in self._seen | current
            if key in current or (key[0] is not None and not self._is_stale(key[0]))
        }

    def _is_stale(self, timestamp: datetime | None) -> bool:
        """Return whether an event at ``timestamp`` is too old to be new."""
        return (
            self._floor is not None
            and timestamp is not None
            and timestamp < self._floor - LATE_EVENT
        )

    @callback
    def _async_fire(self, event: HistoryEvent) -> bool:
        """Fire the event type of a history event, with its details.

        Returns whether it fired: events other than a lock, unlock or jam don't. 0.8
        named the method ``event_type``, which replaced HA's own event type attribute;
        it is ``method`` now, the cloud's text, and ``method_short`` shortens it as the
        app does.
        """
        if (event_type := EVENT_TYPES.get(event.event or "")) is None:
            return False
        self._trigger_event(
            event_type,
            {
                "user": event.user,
                "method": event.event_type,
                "method_short": short_method(event),
                "timestamp": event_epoch(event),
                "event_category": event.event_category,
                "device_name": event.device_name,
            },
        )
        return True


def _key(event: HistoryEvent) -> _EventKey:
    """Return what tells a history event apart from others, leaving out its names."""
    return (
        event.timestamp,
        event.event,
        event.event_type,
        event.event_category,
        event.lse,
    )
