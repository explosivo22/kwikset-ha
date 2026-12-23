"""The integration's actions: Access codes, by Lock.

They are registered once, in ``async_setup``, for every Home. Each takes a Lock's
device (its device registry ID) and keeps the Lock's Access code records in step with
what it sends, since the cloud can't read a code back.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, time, timedelta
from functools import reduce
from operator import or_
from typing import Any, Final

from aiokwikset import (
    AccessCodeMinimumError,
    AccessCodeResult,
    AccessCodeSchedule,
    DayOfWeek,
    ScheduleType,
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
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .access_codes import (
    FIRST_SLOT,
    LAST_SLOT,
    AccessCodeRecord,
    AccessCodeSource,
    iso,
    schedule_type_name,
)
from .const import DOMAIN
from .coordinator import KwiksetConfigEntry, KwiksetCoordinator
from .entity import async_run_command

SERVICE_CREATE_ACCESS_CODE: Final = "create_access_code"
SERVICE_EDIT_ACCESS_CODE: Final = "edit_access_code"
SERVICE_ENABLE_ACCESS_CODE: Final = "enable_access_code"
SERVICE_DISABLE_ACCESS_CODE: Final = "disable_access_code"
SERVICE_DELETE_ACCESS_CODE: Final = "delete_access_code"
SERVICE_LIST_ACCESS_CODES: Final = "list_access_codes"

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
    def records(self) -> Mapping[int, AccessCodeRecord]:
        """Return the Lock's Access code records."""
        return self.coordinator.access_codes.records(self.device_id)

    async def async_save(self, record: AccessCodeRecord) -> AccessCodeRecord:
        """Keep a record, show it on the Lock's entities, and return it as kept."""
        kept = await self.coordinator.access_codes.async_save_record(
            self.device_id, record
        )
        self.coordinator.async_update_access_codes(self.device_id)
        return kept

    async def async_remove(self, slot: int) -> None:
        """Drop the record in a Slot, and show it on the Lock's entities."""
        await self.coordinator.access_codes.async_remove_record(self.device_id, slot)
        self.coordinator.async_update_access_codes(self.device_id)


def _resolve_lock(hass: HomeAssistant, device_id: str) -> _Target:
    """Return the Lock a device registry ID names, if a loaded Home holds it."""
    device = dr.async_get(hass).async_get(device_id)
    lock_id = (
        next((value for domain, value in device.identifiers if domain == DOMAIN), None)
        if device is not None
        else None
    )
    entry: KwiksetConfigEntry | None = (
        hass.config_entries.async_get_entry(device.config_entry_id)
        if device is not None and device.config_entry_id is not None
        else None
    )
    if lock_id is None or entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={"device_id": device_id},
        )
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_loaded",
            translation_placeholders={"title": entry.title},
        )
    if lock_id not in entry.runtime_data.coordinator.data.locks:
        # The Home's own device, or a Lock that left the Home
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={"device_id": device_id},
        )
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
        result = await async_run_command(
            hass,
            target.entry,
            target.entry.runtime_data.client.access_codes.create(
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
        record = await target.async_save(record)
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
        target.entry.runtime_data.client.access_codes.edit(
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
    await target.async_save(record)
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
    api = target.entry.runtime_data.client.access_codes
    send = api.enable if enabled else api.disable
    result = await async_run_command(
        hass, target.entry, send(target.device_id, code, name, schedule, slot)
    )
    new_record = _updated_record(
        record, slot=slot, name=name, code=code, schedule=schedule, enabled=enabled
    )
    await target.async_save(new_record)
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
            target.entry.runtime_data.client.access_codes.delete(
                target.device_id, slot, codes_on_lock=codes_on_lock
            ),
        )
    except AccessCodeMinimumError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="cannot_delete_last_access_code",
        ) from err
    await target.async_remove(slot)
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


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions; those that change a Lock need an admin."""
    for service, handler, schema in (
        (
            SERVICE_CREATE_ACCESS_CODE,
            _async_create_access_code,
            CREATE_ACCESS_CODE_SCHEMA,
        ),
        (SERVICE_EDIT_ACCESS_CODE, _async_edit_access_code, EDIT_ACCESS_CODE_SCHEMA),
        (
            SERVICE_ENABLE_ACCESS_CODE,
            _async_enable_access_code,
            SET_ACCESS_CODE_ENABLED_SCHEMA,
        ),
        (
            SERVICE_DISABLE_ACCESS_CODE,
            _async_disable_access_code,
            SET_ACCESS_CODE_ENABLED_SCHEMA,
        ),
        (
            SERVICE_DELETE_ACCESS_CODE,
            _async_delete_access_code,
            DELETE_ACCESS_CODE_SCHEMA,
        ),
    ):
        async_register_admin_service(
            hass, DOMAIN, service, handler, schema, SupportsResponse.OPTIONAL
        )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_ACCESS_CODES,
        _async_list_access_codes,
        LIST_ACCESS_CODES_SCHEMA,
        SupportsResponse.OPTIONAL,
    )
