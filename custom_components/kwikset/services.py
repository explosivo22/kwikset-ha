"""The integration's actions: Access codes, by Lock.

They are registered once, in ``async_setup``, for every Home. Each takes a Lock's
device (its device registry ID) and keeps the Lock's Access code records in step with
what it sends, since the cloud can't read a code back.
"""

from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, time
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
    ACCESS_CODES,
    FIRST_SLOT,
    LAST_SLOT,
    AccessCodeRecord,
    AccessCodeSource,
    schedule_type_name,
)
from .const import DOMAIN
from .coordinator import KwiksetConfigEntry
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

# 4 to 8 digits; the app keeps codes starting 999999 for itself
_CODE: Final = probatio.All(cv.string, probatio.Match(r"^(?!999999)\d{4,8}$"))
_SLOT: Final = probatio.All(
    probatio.Coerce(int), probatio.Range(min=FIRST_SLOT, max=LAST_SLOT)
)
_SCHEDULE_FIELDS: Final = {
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
        probatio.Required(probatio.Secret(ATTR_CODE)): _CODE,
        probatio.Required(ATTR_NAME): cv.string,
        probatio.Required(ATTR_SCHEDULE_TYPE): probatio.In(list(SCHEDULE_TYPES)),
        # 0, 0.8's default, also means the lowest free Slot
        probatio.Optional(ATTR_SLOT): probatio.All(
            probatio.Coerce(int), probatio.Range(min=0, max=LAST_SLOT)
        ),
        **_SCHEDULE_FIELDS,
    }
)
EDIT_ACCESS_CODE_SCHEMA: Final = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): cv.string,
        probatio.Required(probatio.Secret(ATTR_CODE)): _CODE,
        probatio.Required(ATTR_NAME): cv.string,
        probatio.Required(ATTR_SCHEDULE_TYPE): probatio.In(list(SCHEDULE_TYPES)),
        probatio.Required(ATTR_SLOT): _SLOT,
        **_SCHEDULE_FIELDS,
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
        **_SCHEDULE_FIELDS,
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


def _resolve_lock(
    hass: HomeAssistant, device_id: str
) -> tuple[KwiksetConfigEntry, str]:
    """Return the loaded entry that holds a Lock's device, and the Lock's device ID."""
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
    return entry, lock_id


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
    try:
        return AccessCodeSchedule(schedule_type=schedule_type, **values)
    except ValueError as err:
        # The start isn't before the end, or a year is outside 2000 to 2127
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_schedule",
            translation_placeholders={"error": str(err)},
        ) from err


def _response(result: AccessCodeResult, record: AccessCodeRecord) -> ServiceResponse:
    """Return what 0.8's code actions returned: the message's sync token and the Slot."""
    return {"token": result.token, "slot": record.slot, "name": record.name}


async def _async_save(
    entry: KwiksetConfigEntry, device_id: str, record: AccessCodeRecord
) -> None:
    """Keep a record, and show it on the Lock's entities."""
    await entry.runtime_data.coordinator.access_codes.async_save_record(
        device_id, record
    )
    entry.runtime_data.coordinator.async_update_access_codes(device_id)


async def _async_create_access_code(call: ServiceCall) -> ServiceResponse:
    """Store a new code in the given Slot, or the lowest free one."""
    hass, data = call.hass, call.data
    entry, device_id = _resolve_lock(hass, data[ATTR_DEVICE_ID])
    store = hass.data[ACCESS_CODES]
    slot: int | None = data.get(ATTR_SLOT) or store.lowest_free_slot(device_id)
    if slot is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_free_slot"
        )
    if slot in store.records(device_id):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="slot_occupied",
            translation_placeholders={"slot": str(slot)},
        )
    name = _checked_name(data[ATTR_NAME])
    schedule_type = SCHEDULE_TYPES[data[ATTR_SCHEDULE_TYPE]]
    schedule = _build_schedule(schedule_type, data)
    result = await async_run_command(
        hass,
        entry,
        entry.runtime_data.client.access_codes.create(
            device_id, data[ATTR_CODE], name, schedule, slot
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
    )
    await _async_save(entry, device_id, record)
    return _response(result, record)


async def _async_edit_access_code(call: ServiceCall) -> ServiceResponse:
    """Replace the code, name and schedule in a Slot, and turn the code on."""
    hass, data = call.hass, call.data
    entry, device_id = _resolve_lock(hass, data[ATTR_DEVICE_ID])
    slot: int = data[ATTR_SLOT]
    name = _checked_name(data[ATTR_NAME])
    schedule_type = SCHEDULE_TYPES[data[ATTR_SCHEDULE_TYPE]]
    schedule = _build_schedule(schedule_type, data)
    result = await async_run_command(
        hass,
        entry,
        entry.runtime_data.client.access_codes.edit(
            device_id, data[ATTR_CODE], name, schedule, slot
        ),
    )
    record = _updated_record(
        hass.data[ACCESS_CODES].records(device_id).get(slot),
        slot=slot,
        name=name,
        code=data[ATTR_CODE],
        schedule=schedule,
        enabled=True,
    )
    await _async_save(entry, device_id, record)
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

    A Slot with no record held a code made elsewhere, so its source is the device.
    """
    now = dt_util.utcnow()
    if old is None:
        old = AccessCodeRecord(
            slot=slot, name=name, source=AccessCodeSource.DEVICE, created_at=now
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


async def _async_set_access_code_enabled(
    call: ServiceCall, *, enabled: bool
) -> ServiceResponse:
    """Turn a code on or off, sending its record's PIN, name and schedule.

    Any of those given in the call replaces the record's: a code made in the app has
    no PIN on record, so the call must give it.
    """
    hass, data = call.hass, call.data
    entry, device_id = _resolve_lock(hass, data[ATTR_DEVICE_ID])
    slot: int = data[ATTR_SLOT]
    record = hass.data[ACCESS_CODES].records(device_id).get(slot)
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
    if (
        record is not None
        and record.schedule is not None
        and ATTR_SCHEDULE_TYPE not in data
        and not any(attr in data for attr in _SCHEDULE_ATTRS)
    ):
        schedule = record.schedule
    else:
        recorded = record.schedule_type if record else ScheduleType.UNKNOWN
        schedule = _build_schedule(
            SCHEDULE_TYPES[data[ATTR_SCHEDULE_TYPE]]
            if ATTR_SCHEDULE_TYPE in data
            else recorded
            if recorded is not ScheduleType.UNKNOWN
            else ScheduleType.ALL_DAY,
            data,
        )
    api = entry.runtime_data.client.access_codes
    send = api.enable if enabled else api.disable
    result = await async_run_command(
        hass, entry, send(device_id, code, name, schedule, slot)
    )
    new_record = _updated_record(
        record, slot=slot, name=name, code=code, schedule=schedule, enabled=enabled
    )
    await _async_save(entry, device_id, new_record)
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
    entry, device_id = _resolve_lock(hass, data[ATTR_DEVICE_ID])
    slot: int = data[ATTR_SLOT]
    store = hass.data[ACCESS_CODES]
    try:
        await async_run_command(
            hass,
            entry,
            entry.runtime_data.client.access_codes.delete(
                device_id, slot, codes_on_lock=store.codes_on_lock(device_id, slot)
            ),
        )
    except AccessCodeMinimumError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="cannot_delete_last_access_code",
        ) from err
    await store.async_remove_record(device_id, slot)
    entry.runtime_data.coordinator.async_update_access_codes(device_id)
    return {"slot": slot}


async def _async_list_access_codes(call: ServiceCall) -> ServiceResponse:
    """Return a Lock's Access code records, without their PINs, as 0.8 did."""
    _, device_id = _resolve_lock(call.hass, call.data[ATTR_DEVICE_ID])
    records = call.hass.data[ACCESS_CODES].records(device_id)
    return {
        "access_codes": [
            {
                "slot": record.slot,
                "name": record.name,
                "schedule_type": schedule_type_name(record.schedule_type),
                "enabled": record.enabled,
                "source": record.source.value,
                "created_at": _iso(record.created_at),
                "last_updated": _iso(record.last_updated),
            }
            for record in records.values()
        ],
        "total": len(records),
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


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
