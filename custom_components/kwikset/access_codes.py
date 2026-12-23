"""Access code records: the integration's own record of each Access code on a Lock.

The cloud never returns a PIN or a code's settings, so the integration keeps them in a
``Store``, as the official app keeps its own list. One Store serves every Home: 0.8
kept the records under the same key, by device ID and then by Slot, so they carry over.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from datetime import datetime
from enum import StrEnum
import logging
from typing import Any, Final, override

from aiokwikset import AccessCodeSchedule, DayOfWeek, ScheduleType

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY: Final = f"{DOMAIN}_access_codes"
# v1 is 0.8's, which kept a code still waiting for its Slot under Slot 0
STORAGE_VERSION: Final = 2
# Seconds to gather discovered codes into one write
_SAVE_DELAY: Final = 10
# How many of a Lock's answers to keep for creates not yet recorded
_EARLY_ANSWERS: Final = 16

# The app's Slots (aiokwikset refuses any other)
FIRST_SLOT: Final = 1
LAST_SLOT: Final = 250

ACCESS_CODES: HassKey[AccessCodeStore] = HassKey(f"{DOMAIN}_access_codes")

# Any: the stored JSON, by device ID, then Slot, then field; read with care, since
# nothing checked it
type _StoreData = dict[str, Any]

_SCHEDULE_FIELDS: Final = tuple(field.name for field in fields(AccessCodeSchedule))


class AccessCodeSource(StrEnum):
    """Who created an Access code; the values are 0.8's."""

    HA = "ha"
    # Found on the Lock, such as a code created in the app
    LOCK = "device"


def schedule_type_name(schedule_type: ScheduleType) -> str:
    """Return a schedule type as the actions and 0.8's records name it: ``all_day``."""
    return schedule_type.name.lower()


def _schedule_type(name: object) -> ScheduleType:
    """Return the schedule type a stored name gives, or ``UNKNOWN``."""
    if isinstance(name, str) and name.upper() in ScheduleType.__members__:
        return ScheduleType[name.upper()]
    return ScheduleType.UNKNOWN


@dataclass(frozen=True, slots=True, kw_only=True)
class AccessCodeRecord:
    """What the integration knows about one Access code on a Lock."""

    slot: int
    name: str
    """The code's name; empty for a code found on the Lock."""
    source: AccessCodeSource
    enabled: bool = True
    code: str | None = None
    """The PIN, known only for a code Home Assistant sent."""
    schedule_type: ScheduleType = ScheduleType.UNKNOWN
    schedule: AccessCodeSchedule | None = None
    """The whole schedule; 0.8 kept only its type, so a migrated record has none."""
    created_at: datetime | None = None
    last_updated: datetime | None = None
    sync_token: str | None = None
    """The sync token of the create that stored the code, which the Lock's answer names."""

    def summary(self) -> dict[str, Any]:
        """Return the record without its PIN or schedule, as 0.8 showed it (``Any``: JSON)."""
        return {
            "slot": self.slot,
            "name": self.name,
            "source": self.source.value,
            "enabled": self.enabled,
            "schedule_type": schedule_type_name(self.schedule_type),
        }

    def as_dict(self) -> dict[str, Any]:
        """Return the record as the Store keeps it (``Any``: JSON values)."""
        return {
            "slot": self.slot,
            "name": self.name,
            "code": self.code,
            "schedule_type": schedule_type_name(self.schedule_type),
            "schedule": _schedule_dict(self.schedule),
            "enabled": self.enabled,
            "source": self.source.value,
            "created_at": iso(self.created_at),
            "last_updated": iso(self.last_updated),
            "sync_token": self.sync_token,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AccessCodeRecord | None:
        """Return the record the Store kept, or None if it can't be read."""
        slot = data.get("slot")
        if not isinstance(slot, int) or not FIRST_SLOT <= slot <= LAST_SLOT:
            return None
        schedule_type = _schedule_type(data.get("schedule_type"))
        code = data.get("code")
        try:
            source = AccessCodeSource(str(data.get("source")))
            schedule = _schedule(schedule_type, data.get("schedule"))
        except TypeError, ValueError:
            return None
        return cls(
            slot=slot,
            name=str(data.get("name") or ""),
            code=code if isinstance(code, str) and code else None,
            schedule_type=schedule_type,
            schedule=schedule,
            enabled=bool(data.get("enabled", True)),
            source=source,
            created_at=_datetime(data.get("created_at")),
            last_updated=_datetime(data.get("last_updated")),
            sync_token=token
            if isinstance(token := data.get("sync_token"), str)
            else None,
        )


def _schedule_dict(schedule: AccessCodeSchedule | None) -> dict[str, int | None] | None:
    """Return a schedule's fields as JSON, its type left to the record."""
    if schedule is None:
        return None
    values: dict[str, int | None] = {
        name: getattr(schedule, name)
        for name in _SCHEDULE_FIELDS
        if name not in {"schedule_type", "days_of_week"}
    }
    days = schedule.days_of_week
    values["days_of_week"] = int(days) if days is not None else None
    return values


def _schedule(schedule_type: ScheduleType, data: object) -> AccessCodeSchedule | None:
    """Return a stored schedule; raises ``ValueError`` or ``TypeError`` if it's bad."""
    if data is None:
        return None
    if not isinstance(data, Mapping):
        raise TypeError(data)
    values = {name: data[name] for name in _SCHEDULE_FIELDS if name in data}
    if (days := values.get("days_of_week")) is not None:
        values["days_of_week"] = DayOfWeek(days)
    return AccessCodeSchedule(schedule_type=schedule_type, **values)


def iso(value: datetime | None) -> str | None:
    """Return a time as ISO 8601, or None."""
    return value.isoformat() if value is not None else None


def _datetime(value: object) -> datetime | None:
    return dt_util.parse_datetime(value) if isinstance(value, str) else None


class _RecordStore(Store[_StoreData]):
    """The Store, with the migration from 0.8's version."""

    @override
    async def _async_migrate_func(
        self,
        old_major_version: int,
        old_minor_version: int,
        old_data: _StoreData,
    ) -> _StoreData:
        """Drop 0.8's Slot-0 entries: codes it sent that never learned their Slot."""
        if old_major_version == 1:
            return {
                device_id: {
                    slot: record
                    for slot, record in records.items()
                    if slot != "0"
                    and not (isinstance(record, dict) and record.get("slot") == 0)
                }
                for device_id, records in old_data.items()
                if isinstance(records, dict)
            }
        return old_data


class AccessCodeStore:
    """Every Lock's Access code records, kept in one Store."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Create the store; nothing is read until ``async_load``."""
        # Private: the records hold PINs
        self._store = _RecordStore(
            hass, STORAGE_VERSION, STORAGE_KEY, private=True, atomic_writes=True
        )
        self._records: dict[str, dict[int, AccessCodeRecord]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # Slots the Lock reported for sync tokens no record held yet, by device ID
        self._early_answers: dict[str, dict[str, int]] = {}

    def lock(self, device_id: str) -> asyncio.Lock:
        """Return the lock that keeps a Lock's Slot choice and record write together."""
        return self._locks.setdefault(device_id, asyncio.Lock())

    async def async_load(self) -> None:
        """Read the records, skipping any that can't be read."""
        data = await self._store.async_load() or {}
        for device_id, stored in data.items():
            if not isinstance(stored, dict):
                continue
            records = (
                AccessCodeRecord.from_dict(value)
                for value in stored.values()
                if isinstance(value, dict)
            )
            self._records[device_id] = {
                record.slot: record for record in records if record is not None
            }
        skipped = sum(
            len(stored) for stored in data.values() if isinstance(stored, dict)
        ) - sum(len(records) for records in self._records.values())
        if skipped:
            _LOGGER.warning(
                "Skipped %s Access code records that could not be read", skipped
            )

    def records(self, device_id: str) -> Mapping[int, AccessCodeRecord]:
        """Return a Lock's records by Slot, lowest first."""
        return dict(sorted(self._records.get(device_id, {}).items()))

    def lowest_free_slot(self, device_id: str) -> int | None:
        """Return the lowest Slot no record of the Lock holds, or None if all are held."""
        taken = self._records.get(device_id, {})
        return next(
            (slot for slot in range(FIRST_SLOT, LAST_SLOT + 1) if slot not in taken),
            None,
        )

    def codes_on_lock(self, device_id: str, slot: int) -> int:
        """Return how many codes the Lock holds, counting ``slot`` as one of them.

        Deleting ``slot`` means the Lock holds a code there, recorded or not. A create
        still waiting for the Lock's answer isn't counted otherwise, as the app counts:
        the Lock may never store it.
        """
        stored = {
            held
            for held, record in self._records.get(device_id, {}).items()
            if record.sync_token is None
        }
        return len(stored) + (slot not in stored)

    async def async_save_record(
        self, device_id: str, record: AccessCodeRecord
    ) -> AccessCodeRecord:
        """Keep a record and write it now; returns the record as kept.

        If the Lock already answered the record's create, the record goes to the Slot
        it named. A create whose Slot an answered code took while it waited is kept in
        the lowest free Slot until its own answer places it.
        """
        early = self._early_answers.get(device_id, {})
        if (
            record.sync_token is not None
            and (slot := early.pop(record.sync_token, None)) is not None
        ):
            record = self._place(device_id, record, slot, vacated=record.slot)
        else:
            taken = self._records.setdefault(device_id, {})
            occupant = taken.get(record.slot)
            if (
                record.sync_token is not None
                and occupant is not None
                and occupant.source is AccessCodeSource.HA
                and occupant.sync_token is None
                and (free := self.lowest_free_slot(device_id)) is not None
            ):
                record = replace(record, slot=free)
            taken[record.slot] = record
        await self._store.async_save(self._data())
        return record

    async def async_remove_record(self, device_id: str, slot: int) -> None:
        """Drop the record in a Slot, if any, and write now."""
        self._records.get(device_id, {}).pop(slot, None)
        await self._store.async_save(self._data())

    @callback
    def async_slot_reported(self, device_id: str, sync_token: str, slot: int) -> bool:
        """Place a created code in the Slot the Lock says it stored it in.

        The Lock may choose another Slot than the create asked for. An answer for a
        sync token no record holds yet is kept for the record the create is about to
        write. Returns whether a record changed.
        """
        if not FIRST_SLOT <= slot <= LAST_SLOT:
            return False
        record = next(
            (
                found
                for found in self._records.get(device_id, {}).values()
                if found.sync_token == sync_token
            ),
            None,
        )
        if record is None:
            early = self._early_answers.setdefault(device_id, {})
            early[sync_token] = slot
            while len(early) > _EARLY_ANSWERS:
                del early[next(iter(early))]
            return False
        del self._records[device_id][record.slot]
        self._place(device_id, record, slot, vacated=record.slot)
        # Written at once: the Lock never sends its answer again
        self._store.async_delay_save(self._data, 0)
        return True

    @callback
    def async_create_failed(self, device_id: str, sync_token: str) -> bool:
        """Drop the record of a create the Lock failed to apply; return if one was held.

        Written at once, as an answered create is.
        """
        records = self._records.get(device_id, {})
        slot = next(
            (
                held
                for held, record in records.items()
                if record.sync_token == sync_token
            ),
            None,
        )
        if slot is None:
            return False
        del records[slot]
        self._store.async_delay_save(self._data, 0)
        return True

    @callback
    def _place(
        self, device_id: str, record: AccessCodeRecord, slot: int, *, vacated: int
    ) -> AccessCodeRecord:
        """Put an answered create in the Slot the Lock named, and return it as placed.

        What was recorded there: a code found on the Lock was this one, found before
        its answer, and a confirmed code is gone, since the Lock now holds this one
        there; both are replaced. Another create still waiting for its answer can't be
        there either, so it moves to ``vacated`` (else the lowest free Slot) and waits.
        """
        taken = self._records.setdefault(device_id, {})
        placed = replace(
            record, slot=slot, sync_token=None, last_updated=dt_util.utcnow()
        )
        occupant = taken.get(slot)
        taken[slot] = placed
        if occupant is not None and occupant.sync_token is not None:
            if vacated in taken:
                vacated = self.lowest_free_slot(device_id) or 0
            if vacated:
                taken[vacated] = replace(occupant, slot=vacated)
            else:
                _LOGGER.warning(
                    "No free Slot left for an Access code still waiting for the lock"
                )
        return placed

    @callback
    def async_discover(self, device_id: str, slot: int) -> bool:
        """Record a code the Lock reports in a Slot no record holds.

        Returns whether a record was added. Codes created in the app arrive this way,
        with neither PIN nor settings.
        """
        taken = self._records.setdefault(device_id, {})
        if not FIRST_SLOT <= slot <= LAST_SLOT or slot in taken:
            return False
        now = dt_util.utcnow()
        taken[slot] = AccessCodeRecord(
            slot=slot,
            name="",
            source=AccessCodeSource.LOCK,
            created_at=now,
            last_updated=now,
        )
        self._store.async_delay_save(self._data, _SAVE_DELAY)
        return True

    @callback
    def _data(self) -> _StoreData:
        return {
            device_id: {str(slot): record.as_dict() for slot, record in records.items()}
            for device_id, records in self._records.items()
        }
