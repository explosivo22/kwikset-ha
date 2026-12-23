"""The integration's actions: Access codes, by Lock, and Shared users, by Home.

They are registered once, in ``async_setup``, for every Home. Each Access code action
takes a Lock's device (its device registry ID) and keeps the Lock's Access code records
in step with what it sends, since the cloud can't read a code back. Each Shared user
action takes a Home's config entry, and reads the Home's Shared users again after a
change, so the count shows it without waiting for a poll. ``set_autolock`` is kept from
0.8 but deprecated: the Auto-lock switch and Auto-lock delay select replace it.
"""

from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from functools import reduce
import logging
from operator import or_
from typing import Any, Final

from aiokwikset import (
    AccessCodeMinimumError,
    AccessCodeResult,
    AccessCodeSchedule,
    AccessLevel,
    AccessTime,
    AccessTimeType,
    AutoLockDelay,
    DayOfWeek,
    KwiksetClient,
    ScheduleType,
    UserHomeState,
)
import probatio

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .access_codes import AccessCodeRecord, AccessCodeSource, iso, schedule_type_name
from .const import DOMAIN, FIRST_SLOT, LAST_SLOT, PICKER_DELAYS
from .coordinator import KwiksetConfigEntry, KwiksetCoordinator, kwikset_identifier
from .entity import async_run_command, short_method

SERVICE_CREATE_ACCESS_CODE: Final = "create_access_code"
SERVICE_EDIT_ACCESS_CODE: Final = "edit_access_code"
SERVICE_ENABLE_ACCESS_CODE: Final = "enable_access_code"
SERVICE_DISABLE_ACCESS_CODE: Final = "disable_access_code"
SERVICE_DELETE_ACCESS_CODE: Final = "delete_access_code"
SERVICE_LIST_ACCESS_CODES: Final = "list_access_codes"
SERVICE_GET_HISTORY: Final = "get_history"
SERVICE_INVITE_USER: Final = "invite_user"
SERVICE_UPDATE_USER: Final = "update_user"
SERVICE_DELETE_USER: Final = "delete_user"
SERVICE_LIST_USERS: Final = "list_users"
SERVICE_SET_AUTOLOCK: Final = "set_autolock"

_LOGGER = logging.getLogger(__name__)

# The release that removes set_autolock, as a breaking change
SET_AUTOLOCK_REMOVED_IN: Final = "0.10.0"

ATTR_DEVICE_ID: Final = "device_id"
ATTR_CODE: Final = "code"
ATTR_NAME: Final = "name"
ATTR_SLOT: Final = "slot"
ATTR_SCHEDULE_TYPE: Final = "schedule_type"
ATTR_START_TIME: Final = "start_time"
ATTR_END_TIME: Final = "end_time"
ATTR_START_DATE: Final = "start_date"
ATTR_END_DATE: Final = "end_date"
ATTR_DAYS_OF_WEEK: Final = "days_of_week"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_EMAIL: Final = "email"
ATTR_ACCESS_LEVEL: Final = "access_level"
ATTR_NICKNAME: Final = "nickname"
ATTR_ALLOWED_DEVICES: Final = "allowed_devices"
ATTR_ACCESS_TIME_TYPE: Final = "access_time_type"
ATTR_DAYS: Final = "days"
ATTR_ENABLED: Final = "enabled"
ATTR_DELAY: Final = "delay"
ATTR_COUNT: Final = "count"

# The schedule types a Lock takes, by the names 0.8's actions used
SCHEDULE_TYPES: Final = {
    schedule_type_name(schedule_type): schedule_type
    for schedule_type in (
        ScheduleType.ALL_DAY,
        ScheduleType.DATE_RANGE,
        ScheduleType.WEEKLY,
        ScheduleType.ONE_TIME_UNLIMITED,
        ScheduleType.ONE_TIME_24_HOUR,
    )
}
DAYS: Final = {day.name.lower(): day for day in DayOfWeek if day.name is not None}
# A Shared user's access levels, by the names the selector offers and by 0.8's ("Admin")
ACCESS_LEVELS: Final = {
    **{level.name.lower(): level for level in (AccessLevel.ADMIN, AccessLevel.MEMBER)},
    **{str(level): level for level in (AccessLevel.ADMIN, AccessLevel.MEMBER)},
}
ACCESS_TIME_TYPES: Final = {
    "date_range": AccessTimeType.DATE_RANGE,
    "weekly": AccessTimeType.WEEKLY,
}
# The short day names a Shared user's weekly schedule sends ("Sun"), by the names the
# selector offers and by 0.8's, which were the short names themselves
SHORT_DAYS: Final = {
    **{name: name[:3].title() for name in DAYS},
    **{name[:3].title(): name[:3].title() for name in DAYS},
}
_SCHEDULE_ATTRS: Final = (
    ATTR_START_TIME,
    ATTR_END_TIME,
    ATTR_START_DATE,
    ATTR_END_DATE,
    ATTR_DAYS_OF_WEEK,
)

# A name's limits, in UTF-16 units as the app counts them
_MIN_NAME: Final = 2
_MAX_NAME: Final = 14

# 4 to 8 ASCII digits (\d would take any script's digits)
_CODE: Final = probatio.All(cv.string, probatio.Match(r"^[0-9]{4,8}$"))
# A new code may not start 999999, which the app keeps for itself
_NEW_CODE: Final = probatio.All(cv.string, probatio.Match(r"^(?!999999)[0-9]{4,8}$"))
# The years a schedule's dates can be written in
_FIRST_YEAR: Final = 2000
_LAST_YEAR: Final = 2127
# Sorts before any real time
_EPOCH: Final = dt_util.utc_from_timestamp(0)
_SLOT: Final = probatio.All(
    probatio.Coerce(int), probatio.Range(min=FIRST_SLOT, max=LAST_SLOT)
)
_SCHEDULE_SCHEMA: Final = {
    probatio.Optional(ATTR_START_TIME): cv.time,
    probatio.Optional(ATTR_END_TIME): cv.time,
    probatio.Optional(ATTR_START_DATE): cv.date,
    probatio.Optional(ATTR_END_DATE): cv.date,
    probatio.Optional(ATTR_DAYS_OF_WEEK): probatio.All(
        probatio.EnsureList(), [probatio.In(list(DAYS))]
    ),
}

CREATE_ACCESS_CODE_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        probatio.Required(probatio.Secret(ATTR_CODE)): _NEW_CODE,
        probatio.Required(ATTR_NAME): cv.string,
        probatio.Required(ATTR_SCHEDULE_TYPE): probatio.In(list(SCHEDULE_TYPES)),
        # 0, 0.8's default, also means the lowest free Slot
        probatio.Optional(ATTR_SLOT): probatio.All(
            probatio.Coerce(int), probatio.Range(min=0, max=LAST_SLOT)
        ),
        **_SCHEDULE_SCHEMA,
    }
)
EDIT_ACCESS_CODE_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        probatio.Required(probatio.Secret(ATTR_CODE)): _CODE,
        probatio.Required(ATTR_NAME): cv.string,
        probatio.Required(ATTR_SCHEDULE_TYPE): probatio.In(list(SCHEDULE_TYPES)),
        probatio.Required(ATTR_SLOT): _SLOT,
        **_SCHEDULE_SCHEMA,
    }
)
# Enable and disable take only the Slot; the rest comes from the record unless given
SET_ACCESS_CODE_ENABLED_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        probatio.Required(ATTR_SLOT): _SLOT,
        probatio.Optional(probatio.Secret(ATTR_CODE)): _CODE,
        probatio.Optional(ATTR_NAME): cv.string,
        probatio.Optional(ATTR_SCHEDULE_TYPE): probatio.In(list(SCHEDULE_TYPES)),
        **_SCHEDULE_SCHEMA,
    }
)
DELETE_ACCESS_CODE_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        probatio.Required(ATTR_SLOT): _SLOT,
    }
)
LIST_ACCESS_CODES_SCHEMA: Final = probatio.Schema(
    {probatio.Required(ATTR_DEVICE_ID): cv.string}
)
# How many of a Lock's latest history events get_history returns; the cloud gave a
# real Lock 200 of its 1,222 when asked (spec open item 3)
DEFAULT_HISTORY_COUNT: Final = 20
MAX_HISTORY_COUNT: Final = 200
GET_HISTORY_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        probatio.Optional(ATTR_COUNT, default=DEFAULT_HISTORY_COUNT): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=MAX_HISTORY_COUNT)
        ),
    }
)

# One @, with something on each side; the library refuses an empty email, "." or ".."
_EMAIL: Final = probatio.All(cv.string, probatio.Match(r"^[^@\s]+@[^@\s]+$"))
_ACCESS_TIME_SCHEMA: Final = {
    probatio.Optional(ATTR_ACCESS_TIME_TYPE): probatio.In(list(ACCESS_TIME_TYPES)),
    probatio.Optional(ATTR_START_DATE): cv.date,
    probatio.Optional(ATTR_END_DATE): cv.date,
    probatio.Optional(ATTR_START_TIME): cv.time,
    probatio.Optional(ATTR_END_TIME): cv.time,
    probatio.Optional(ATTR_DAYS): probatio.All(
        probatio.EnsureList(), [probatio.In(list(SHORT_DAYS))]
    ),
}
INVITE_USER_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        probatio.Required(ATTR_EMAIL): _EMAIL,
        probatio.Required(ATTR_ACCESS_LEVEL): probatio.In(list(ACCESS_LEVELS)),
        probatio.Required(ATTR_NICKNAME): cv.string,
        probatio.Required(ATTR_ALLOWED_DEVICES): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        **_ACCESS_TIME_SCHEMA,
    }
)
UPDATE_USER_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        probatio.Required(ATTR_EMAIL): _EMAIL,
        probatio.Required(ATTR_ACCESS_LEVEL): probatio.In(list(ACCESS_LEVELS)),
        probatio.Required(ATTR_ALLOWED_DEVICES): probatio.All(
            probatio.EnsureList(), [cv.string]
        ),
        **_ACCESS_TIME_SCHEMA,
    }
)
DELETE_USER_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        probatio.Required(ATTR_EMAIL): _EMAIL,
    }
)
LIST_USERS_SCHEMA: Final = probatio.Schema(
    {probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string}
)
# 0.8's fields: the delay is one the app's picker offers, sent as text by its selector
SET_AUTOLOCK_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        probatio.Required(ATTR_ENABLED): cv.boolean,
        probatio.Optional(ATTR_DELAY): probatio.All(
            probatio.Coerce(int), probatio.In(PICKER_DELAYS)
        ),
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Target:
    """The Lock an action is for, and the loaded entry of its Home."""

    entry: KwiksetConfigEntry
    device_id: str
    """The Lock's own device ID, as the cloud names it."""

    @property
    def coordinator(self) -> KwiksetCoordinator:
        """Return the Home's coordinator."""
        return self.entry.runtime_data.coordinator

    @property
    def client(self) -> KwiksetClient:
        """Return the client of the Home's account."""
        return self.entry.runtime_data.client

    @property
    def records(self) -> Mapping[int, AccessCodeRecord]:
        """Return the Lock's Access code records."""
        return self.coordinator.access_codes.records(self.device_id)


def _device_not_found(registry_id: str) -> ServiceValidationError:
    """Return the error for a registry device that isn't a Lock of a loaded Home."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="device_not_found",
        translation_placeholders={"device_id": registry_id},
    )


def _check_loaded(entry: KwiksetConfigEntry) -> None:
    """Refuse an action on a Home whose entry isn't loaded."""
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_loaded",
            translation_placeholders={"title": entry.title},
        )


def _resolve_lock(hass: HomeAssistant, registry_id: str) -> _Target:
    """Return the Lock a device registry ID names, if a loaded Home holds it."""
    device = dr.async_get(hass).async_get(registry_id)
    lock_id = kwikset_identifier(device)
    entry: KwiksetConfigEntry | None = (
        hass.config_entries.async_get_entry(device.config_entry_id)
        if device is not None and device.config_entry_id is not None
        else None
    )
    if lock_id is None or entry is None or entry.domain != DOMAIN:
        raise _device_not_found(registry_id)
    _check_loaded(entry)
    if lock_id not in entry.runtime_data.coordinator.data.locks:
        # The Home's own device, or a Lock that left the Home
        raise _device_not_found(registry_id)
    return _Target(entry=entry, device_id=lock_id)


def _checked_name(name: str) -> str:
    """Return a code's name if a Lock takes it: 2 to 14 UTF-16 units."""
    if not _MIN_NAME <= len(name.encode("utf-16-le")) // 2 <= _MAX_NAME:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_access_code_name",
            translation_placeholders={"min": str(_MIN_NAME), "max": str(_MAX_NAME)},
        )
    return name


def _build_schedule(
    schedule_type: ScheduleType, data: Mapping[str, Any]
) -> AccessCodeSchedule:
    """Return the schedule an action's fields describe (``Any``: the call's data).

    A date range needs both dates and a one-time 24-hour code its start date: neither
    has a default. A weekly code needs its days. Times default to the whole day.
    """
    start_time: time | None = data.get(ATTR_START_TIME)
    end_time: time | None = data.get(ATTR_END_TIME)
    start_date: date | None = data.get(ATTR_START_DATE)
    end_date: date | None = data.get(ATTR_END_DATE)
    days: list[str] = data.get(ATTR_DAYS_OF_WEEK) or []
    missing: str | None = None
    match schedule_type:
        case ScheduleType.DATE_RANGE if start_date is None or end_date is None:
            missing = "missing_schedule_dates"
        case ScheduleType.ONE_TIME_24_HOUR if start_date is None:
            missing = "missing_schedule_start_date"
        case ScheduleType.WEEKLY if not days:
            missing = "missing_schedule_days"
        case _:
            pass
    if missing is not None:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key=missing)
    # Any: the schedule's fields, each of its own type
    values: dict[str, Any] = {}
    if start_time is not None:
        values |= {"start_hour": start_time.hour, "start_minute": start_time.minute}
    if end_time is not None:
        values |= {"end_hour": end_time.hour, "end_minute": end_time.minute}
    if start_date is not None:
        values |= {
            "start_year": start_date.year,
            "start_month": start_date.month,
            "start_day": start_date.day,
        }
    if end_date is not None:
        values |= {
            "end_year": end_date.year,
            "end_month": end_date.month,
            "end_day": end_date.day,
        }
    if days:
        values["days_of_week"] = reduce(or_, (DAYS[day] for day in days))
    last_day = (
        start_date + timedelta(days=1)
        if schedule_type is ScheduleType.ONE_TIME_24_HOUR and start_date is not None
        else end_date
    )
    if any(
        day is not None and not _FIRST_YEAR <= day.year <= _LAST_YEAR
        for day in (start_date, last_day)
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="schedule_year_out_of_range",
            translation_placeholders={
                "first": str(_FIRST_YEAR),
                "last": str(_LAST_YEAR),
            },
        )
    try:
        return AccessCodeSchedule(schedule_type=schedule_type, **values)
    except ValueError as err:
        # What the checks above leave: the start isn't before the end
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="schedule_ends_before_start"
        ) from err


def _response(result: AccessCodeResult, record: AccessCodeRecord) -> ServiceResponse:
    """Return what 0.8's code actions returned: the message's sync token and the Slot."""
    return {"token": result.token, "slot": record.slot, "name": record.name}


def _check_pin_allowed(code: str, records: Mapping[int, AccessCodeRecord]) -> None:
    """Refuse a new PIN that starts with the same 4 digits as one on record.

    The app refuses a new code equal to another on the Lock, or sharing its first 4
    digits (``isAccessCodeAllowed``); every PIN has at least 4, so comparing them
    covers both. Only the PINs Home Assistant sent are known.
    """
    for slot, record in records.items():
        if record.code is not None and record.code[:4] == code[:4]:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="access_code_too_similar",
                translation_placeholders={"slot": str(slot)},
            )


async def _async_create_access_code(call: ServiceCall) -> ServiceResponse:
    """Store a new code in the given Slot, or the lowest free one."""
    hass, data = call.hass, call.data
    target = _resolve_lock(hass, data[ATTR_DEVICE_ID])
    name = _checked_name(data[ATTR_NAME])
    schedule_type = SCHEDULE_TYPES[data[ATTR_SCHEDULE_TYPE]]
    schedule = _build_schedule(schedule_type, data)
    store = target.coordinator.access_codes
    # Held until the record is written, so creates sent together take different Slots
    async with store.lock(target.device_id):
        slot: int | None = data.get(ATTR_SLOT) or store.lowest_free_slot(
            target.device_id
        )
        if slot is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_free_slot"
            )
        if slot in target.records:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="slot_occupied",
                translation_placeholders={"slot": str(slot)},
            )
        _check_pin_allowed(data[ATTR_CODE], target.records)
        result = await async_run_command(
            hass,
            target.entry,
            target.client.access_codes.create(
                target.device_id, data[ATTR_CODE], name, schedule, slot
            ),
        )
        now = dt_util.utcnow()
        record = AccessCodeRecord(
            slot=slot,
            name=name,
            code=data[ATTR_CODE],
            schedule_type=schedule_type,
            schedule=schedule,
            source=AccessCodeSource.HA,
            created_at=now,
            last_updated=now,
            sync_token=result.token,
        )
        # The Lock may already have answered with the Slot it used
        record = await target.coordinator.async_save_access_code(
            target.device_id, record
        )
    return _response(result, record)


async def _async_edit_access_code(call: ServiceCall) -> ServiceResponse:
    """Replace the code, name and schedule in a Slot, and turn the code on."""
    hass, data = call.hass, call.data
    target = _resolve_lock(hass, data[ATTR_DEVICE_ID])
    slot: int = data[ATTR_SLOT]
    name = _checked_name(data[ATTR_NAME])
    schedule = _build_schedule(SCHEDULE_TYPES[data[ATTR_SCHEDULE_TYPE]], data)
    result = await async_run_command(
        hass,
        target.entry,
        target.client.access_codes.edit(
            target.device_id, data[ATTR_CODE], name, schedule, slot
        ),
    )
    record = _updated_record(
        target.records.get(slot),
        slot=slot,
        name=name,
        code=data[ATTR_CODE],
        schedule=schedule,
        enabled=True,
    )
    await target.coordinator.async_save_access_code(target.device_id, record)
    return _response(result, record)


def _updated_record(
    old: AccessCodeRecord | None,
    *,
    slot: int,
    name: str,
    code: str,
    schedule: AccessCodeSchedule,
    enabled: bool,
) -> AccessCodeRecord:
    """Return the record of a Slot after a message replaced everything in it.

    A Slot with no record is recorded as Home Assistant's, as 0.8 did.
    """
    now = dt_util.utcnow()
    if old is None:
        old = AccessCodeRecord(
            slot=slot, name=name, source=AccessCodeSource.HA, created_at=now
        )
    return replace(
        old,
        name=name,
        code=code,
        schedule_type=schedule.schedule_type,
        schedule=schedule,
        enabled=enabled,
        last_updated=now,
    )


def _schedule_for(
    record: AccessCodeRecord | None, data: Mapping[str, Any]
) -> AccessCodeSchedule:
    """Return the schedule to send with a code turned on or off (``Any``: call data).

    The record's whole schedule, unless the call gives schedule fields. Then they
    build one of the call's type, else the record's, else always on.
    """
    overrides = ATTR_SCHEDULE_TYPE in data or any(
        attr in data for attr in _SCHEDULE_ATTRS
    )
    if record is not None and record.schedule is not None and not overrides:
        return record.schedule
    if ATTR_SCHEDULE_TYPE in data:
        schedule_type = SCHEDULE_TYPES[data[ATTR_SCHEDULE_TYPE]]
    elif record is not None and record.schedule_type is not ScheduleType.UNKNOWN:
        schedule_type = record.schedule_type
    else:
        schedule_type = ScheduleType.ALL_DAY
    return _build_schedule(schedule_type, data)


async def _async_set_access_code_enabled(
    call: ServiceCall, *, enabled: bool
) -> ServiceResponse:
    """Turn a code on or off, sending its record's PIN, name and schedule.

    Any of those given in the call replaces the record's: a code made in the app has
    no PIN on record, so the call must give it.
    """
    hass, data = call.hass, call.data
    target = _resolve_lock(hass, data[ATTR_DEVICE_ID])
    slot: int = data[ATTR_SLOT]
    record = target.records.get(slot)
    code: str | None = data.get(ATTR_CODE) or (record.code if record else None)
    if code is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="access_code_not_recorded",
            translation_placeholders={"slot": str(slot)},
        )
    name = _checked_name(
        data.get(ATTR_NAME) or (record.name if record else "") or f"Code {slot}"
    )
    schedule = _schedule_for(record, data)
    api = target.client.access_codes
    send = api.enable if enabled else api.disable
    result = await async_run_command(
        hass, target.entry, send(target.device_id, code, name, schedule, slot)
    )
    new_record = _updated_record(
        record, slot=slot, name=name, code=code, schedule=schedule, enabled=enabled
    )
    await target.coordinator.async_save_access_code(target.device_id, new_record)
    return _response(result, new_record)


async def _async_enable_access_code(call: ServiceCall) -> ServiceResponse:
    """Turn a code on."""
    return await _async_set_access_code_enabled(call, enabled=True)


async def _async_disable_access_code(call: ServiceCall) -> ServiceResponse:
    """Turn a code off without deleting it."""
    return await _async_set_access_code_enabled(call, enabled=False)


async def _async_delete_access_code(call: ServiceCall) -> ServiceResponse:
    """Delete the code in a Slot, keeping at least one code on the Lock."""
    hass, data = call.hass, call.data
    target = _resolve_lock(hass, data[ATTR_DEVICE_ID])
    slot: int = data[ATTR_SLOT]
    codes_on_lock = target.coordinator.access_codes.codes_on_lock(
        target.device_id, slot
    )
    try:
        await async_run_command(
            hass,
            target.entry,
            target.client.access_codes.delete(
                target.device_id, slot, codes_on_lock=codes_on_lock
            ),
        )
    except AccessCodeMinimumError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="cannot_delete_last_access_code",
        ) from err
    await target.coordinator.async_remove_access_code(target.device_id, slot)
    return {"slot": slot}


async def _async_list_access_codes(call: ServiceCall) -> ServiceResponse:
    """Return a Lock's Access code records, without their PINs, as 0.8 did."""
    records = _resolve_lock(call.hass, call.data[ATTR_DEVICE_ID]).records
    return {
        "access_codes": [
            {
                **record.summary(),
                "created_at": iso(record.created_at),
                "last_updated": iso(record.last_updated),
            }
            for record in records.values()
        ],
        "total": len(records),
    }


async def _async_get_history(call: ServiceCall) -> ServiceResponse:
    """Return a Lock's latest history events as the cloud holds them, newest first.

    The cloud's own order can be a second out, so they are sorted by time; an untimed
    event goes last. Each read asks the cloud and leaves the coordinator's data alone.
    """
    target = _resolve_lock(call.hass, call.data[ATTR_DEVICE_ID])
    page = await async_run_command(
        call.hass,
        target.entry,
        target.client.history.get(target.device_id, top=call.data[ATTR_COUNT]),
    )
    events = sorted(
        page.events,
        key=lambda event: (event.timestamp is not None, event.timestamp or _EPOCH),
        reverse=True,
    )
    return {
        "events": [
            {
                "event": event.event,
                "method": event.event_type,
                "method_short": short_method(event),
                "user": event.user,
                # The library's times are UTC already
                "timestamp": iso(event.timestamp),
                "category": event.event_category,
            }
            for event in events
        ]
    }


def _resolve_home(hass: HomeAssistant, entry_id: str) -> KwiksetConfigEntry:
    """Return the loaded entry of the Home a config entry ID names."""
    entry: KwiksetConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_found",
            translation_placeholders={"config_entry_id": entry_id},
        )
    _check_loaded(entry)
    return entry


def _home_lock_ids(
    hass: HomeAssistant, entry: KwiksetConfigEntry, registry_ids: list[str]
) -> list[str]:
    """Return the Locks' own device IDs for device registry IDs, each of the Home."""
    registry = dr.async_get(hass)
    locks = entry.runtime_data.coordinator.data.locks
    lock_ids: list[str] = []
    for registry_id in registry_ids:
        device = registry.async_get(registry_id)
        lock_id = (
            kwikset_identifier(device)
            if device is not None and device.config_entry_id == entry.entry_id
            else None
        )
        if lock_id is None or lock_id not in locks:
            raise _device_not_found(registry_id)
        lock_ids.append(lock_id)
    return lock_ids


def _epoch_seconds(day: date, at: time = time()) -> str:
    """Return a day and time in UTC as the epoch seconds a Shared user's schedule sends.

    As 0.8 sent them: dates at midnight UTC, and times on a day in UTC.
    """
    return str(int(datetime.combine(day, at, tzinfo=dt_util.UTC).timestamp()))


def _build_access_time(data: Mapping[str, Any]) -> AccessTime | None:
    """Return when a Shared user may use the Locks, or None for always (``Any``: data).

    A date range needs both dates; a weekly schedule its times and days.
    """
    if (kind := data.get(ATTR_ACCESS_TIME_TYPE)) is None:
        return None
    access_time_type = ACCESS_TIME_TYPES[kind]
    if access_time_type is AccessTimeType.DATE_RANGE:
        start_date: date | None = data.get(ATTR_START_DATE)
        end_date: date | None = data.get(ATTR_END_DATE)
        if start_date is None or end_date is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="missing_schedule_dates"
            )
        if end_date < start_date:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="access_time_ends_before_start",
            )
        return AccessTime(
            type=access_time_type,
            start_date=_epoch_seconds(start_date),
            end_date=_epoch_seconds(end_date),
        )
    start_time: time | None = data.get(ATTR_START_TIME)
    end_time: time | None = data.get(ATTR_END_TIME)
    days: list[str] = data.get(ATTR_DAYS) or []
    if start_time is None or end_time is None or not days:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="missing_access_time_weekly"
        )
    today = dt_util.utcnow().date()
    return AccessTime(
        type=access_time_type,
        start_time=_epoch_seconds(today, start_time),
        end_time=_epoch_seconds(today, end_time),
        days=list(dict.fromkeys(SHORT_DAYS[day] for day in days)),
    )


async def _async_change_sharing(
    hass: HomeAssistant, entry: KwiksetConfigEntry, change: Awaitable[None]
) -> None:
    """Send a change to the Home's sharing, then read its Shared users again."""
    await async_run_command(hass, entry, change)
    await entry.runtime_data.coordinator.async_refresh_shared_users()


@dataclass(frozen=True, slots=True, kw_only=True)
class _Sharing:
    """What ``invite_user`` and ``update_user`` give a Shared user, from the call."""

    entry: KwiksetConfigEntry
    email: str
    access_level: AccessLevel
    lock_ids: list[str]
    """The Locks' own device IDs."""
    access_time: AccessTime | None

    @classmethod
    def from_call(cls, call: ServiceCall) -> _Sharing:
        """Read and check the call's Home, person, access level, Locks and schedule."""
        hass, data = call.hass, call.data
        entry = _resolve_home(hass, data[ATTR_CONFIG_ENTRY_ID])
        return cls(
            entry=entry,
            email=data[ATTR_EMAIL],
            access_level=ACCESS_LEVELS[data[ATTR_ACCESS_LEVEL]],
            lock_ids=_home_lock_ids(hass, entry, data[ATTR_ALLOWED_DEVICES]),
            access_time=_build_access_time(data),
        )

    @property
    def home_id(self) -> str:
        """Return the Home's ID."""
        return self.entry.runtime_data.coordinator.home_id

    def response(self) -> ServiceResponse:
        """Return what 0.8's invite and update returned."""
        return {"email": self.email, "access_level": str(self.access_level)}


async def _async_invite_user(call: ServiceCall) -> ServiceResponse:
    """Share the Home with someone, on the given Locks and schedule."""
    sharing = _Sharing.from_call(call)
    await _async_change_sharing(
        call.hass,
        sharing.entry,
        sharing.entry.runtime_data.client.homes.invite_user(
            sharing.home_id,
            sharing.email,
            sharing.access_level,
            call.data[ATTR_NICKNAME],
            sharing.lock_ids,
            access_time=sharing.access_time,
        ),
    )
    return sharing.response()


async def _async_update_user(call: ServiceCall) -> ServiceResponse:
    """Change a Shared user's access level, Locks and, if given, schedule."""
    sharing = _Sharing.from_call(call)
    await _async_change_sharing(
        call.hass,
        sharing.entry,
        sharing.entry.runtime_data.client.homes.update_user(
            sharing.home_id,
            sharing.email,
            access_level=sharing.access_level,
            allowed_devices=sharing.lock_ids,
            access_time=sharing.access_time,
        ),
    )
    return sharing.response()


async def _async_delete_user(call: ServiceCall) -> ServiceResponse:
    """Stop sharing the Home with someone."""
    hass, data = call.hass, call.data
    entry = _resolve_home(hass, data[ATTR_CONFIG_ENTRY_ID])
    home_id = entry.runtime_data.coordinator.home_id
    await _async_change_sharing(
        hass,
        entry,
        entry.runtime_data.client.homes.remove_user(home_id, data[ATTR_EMAIL]),
    )
    return {"email": data[ATTR_EMAIL]}


async def _async_list_users(call: ServiceCall) -> ServiceResponse:
    """Return the Home's Shared users as the cloud lists them now, as 0.8 did."""
    hass = call.hass
    entry = _resolve_home(hass, call.data[ATTR_CONFIG_ENTRY_ID])
    coordinator = entry.runtime_data.coordinator
    shared_users = await async_run_command(
        hass,
        entry,
        entry.runtime_data.client.homes.list_shared_users(coordinator.home_id),
    )
    coordinator.async_set_shared_users(shared_users)
    return {
        "users": [
            {
                # 0.8's three keys
                "name": shared_user.shared_with_name or "",
                "email": shared_user.email,
                "access_level": (
                    str(shared_user.access_level)
                    if shared_user.access_level is not None
                    else ""
                ),
                # Added in 0.9, in the form invite_user and update_user take
                "state": _name(shared_user.state),
                "allowed_devices": [
                    *_registry_ids(hass, entry, shared_user.allowed_devices or [])
                ],
                "access_time_type": _name(
                    shared_user.access_time.type
                    if shared_user.access_time is not None
                    else None
                ),
            }
            for shared_user in shared_users
        ],
        "total": len(shared_users),
    }


def _name(value: UserHomeState | AccessTimeType | None) -> str:
    """Return a library enum as the actions name it (``date_range``), or ``""``."""
    if value is None or value.name == "UNKNOWN":
        return ""
    return value.name.lower()


def _registry_ids(
    hass: HomeAssistant, entry: KwiksetConfigEntry, lock_ids: list[str]
) -> list[str]:
    """Return the device registry IDs of the Home's Locks among ``lock_ids``."""
    registry = dr.async_get(hass)
    devices = (
        registry.async_get_device_by_identifier((DOMAIN, lock_id), entry.entry_id)
        for lock_id in lock_ids
    )
    return [device.id for device in devices if device is not None]


@callback
def _async_warn_set_autolock(hass: HomeAssistant, entry: KwiksetConfigEntry) -> None:
    """Log that set_autolock is deprecated, and raise the Home's repair issue for it."""
    _LOGGER.warning(
        "The set_autolock action is deprecated and will be removed in %s; use each "
        "Lock's Auto-lock switch and Auto-lock delay select instead",
        SET_AUTOLOCK_REMOVED_IN,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"deprecated_set_autolock_{entry.entry_id}",
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_set_autolock",
        translation_placeholders={"version": SET_AUTOLOCK_REMOVED_IN},
    )


async def _async_set_autolock(call: ServiceCall) -> ServiceResponse:
    """Turn a Lock's auto-lock on or off (deprecated), and show it at once.

    On, with the delay given or 0.8's 30 seconds. Off, with the delay given or the
    Lock's own, as the Auto-lock switch sends it, so the Lock keeps it.
    """
    hass, data = call.hass, call.data
    target = _resolve_lock(hass, data[ATTR_DEVICE_ID])
    _async_warn_set_autolock(hass, target.entry)
    enabled: bool = data[ATTR_ENABLED]
    coordinator = target.coordinator
    device = coordinator.data.locks[target.device_id].device
    delay: int | None = data.get(
        ATTR_DELAY, int(AutoLockDelay.S30) if enabled else device.autolock_delay
    )
    await async_run_command(
        hass,
        target.entry,
        target.client.commands.set_autolock(target.device_id, enabled, delay),
    )
    coordinator.async_apply_command(
        device, replace(device, autolock_enabled=enabled, autolock_delay=delay)
    )
    # As 0.8 answered: the delay is 0 while auto-lock is off
    return {ATTR_ENABLED: enabled, ATTR_DELAY: delay if enabled else 0}


@dataclass(frozen=True, slots=True, kw_only=True)
class _AdminAction:
    """An action that changes a Lock, its codes or the Home's users: admins only."""

    service: str
    handler: Callable[[ServiceCall], Coroutine[Any, Any, ServiceResponse]]
    schema: probatio.Schema


_ADMIN_ACTIONS: Final = (
    _AdminAction(
        service=SERVICE_CREATE_ACCESS_CODE,
        handler=_async_create_access_code,
        schema=CREATE_ACCESS_CODE_SCHEMA,
    ),
    _AdminAction(
        service=SERVICE_EDIT_ACCESS_CODE,
        handler=_async_edit_access_code,
        schema=EDIT_ACCESS_CODE_SCHEMA,
    ),
    _AdminAction(
        service=SERVICE_ENABLE_ACCESS_CODE,
        handler=_async_enable_access_code,
        schema=SET_ACCESS_CODE_ENABLED_SCHEMA,
    ),
    _AdminAction(
        service=SERVICE_DISABLE_ACCESS_CODE,
        handler=_async_disable_access_code,
        schema=SET_ACCESS_CODE_ENABLED_SCHEMA,
    ),
    _AdminAction(
        service=SERVICE_DELETE_ACCESS_CODE,
        handler=_async_delete_access_code,
        schema=DELETE_ACCESS_CODE_SCHEMA,
    ),
    _AdminAction(
        service=SERVICE_INVITE_USER,
        handler=_async_invite_user,
        schema=INVITE_USER_SCHEMA,
    ),
    _AdminAction(
        service=SERVICE_UPDATE_USER,
        handler=_async_update_user,
        schema=UPDATE_USER_SCHEMA,
    ),
    _AdminAction(
        service=SERVICE_DELETE_USER,
        handler=_async_delete_user,
        schema=DELETE_USER_SCHEMA,
    ),
    _AdminAction(
        service=SERVICE_SET_AUTOLOCK,
        handler=_async_set_autolock,
        schema=SET_AUTOLOCK_SCHEMA,
    ),
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions; those that change a Lock or its users need an admin."""
    for action in _ADMIN_ACTIONS:
        async_register_admin_service(
            hass,
            DOMAIN,
            action.service,
            action.handler,
            action.schema,
            SupportsResponse.OPTIONAL,
        )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_ACCESS_CODES,
        _async_list_access_codes,
        LIST_ACCESS_CODES_SCHEMA,
        SupportsResponse.OPTIONAL,
    )
    # Response only: reading the history is all it does
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_HISTORY,
        _async_get_history,
        GET_HISTORY_SCHEMA,
        SupportsResponse.ONLY,
    )
    # Response only, as in 0.8: listing is all it does
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_USERS,
        _async_list_users,
        LIST_USERS_SCHEMA,
        SupportsResponse.ONLY,
    )
