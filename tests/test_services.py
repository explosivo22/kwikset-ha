"""Tests for the Access code and Shared user actions, and the deprecated set_autolock."""

import asyncio
from dataclasses import replace
from datetime import date
import logging
from typing import Any, cast
from unittest.mock import AsyncMock

from aiokwikset import (
    AccessCodeMinimumError,
    AccessCodeResult,
    AccessCodeSchedule,
    AccessLevel,
    AccessTime,
    AccessTimeType,
    ApiError,
    CommandFailedError,
    DayOfWeek,
    HistoryEvent,
    KwiksetConnectionError,
    ReauthRequiredError,
    ScheduleType,
    SharedUser,
    UserHomeState,
)
from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser

from custom_components.kwikset.const import DOMAIN
from homeassistant.core import Context, HomeAssistant, ServiceResponse
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from .common import (
    MOCK_DEVICE_ID,
    MOCK_HOME_ID,
    LiveUpdates,
    device_event,
    load_models,
    reauth_flows,
    recorded_history,
    recorded_home_event,
    shared_users,
)

ACCESS_CODES = "sensor.lock_1_access_codes"
TOKEN = "REDACTED-TOKEN-1"  # devices_accesscode_create.json's sync token

pytestmark = pytest.mark.usefixtures("init_integration")


@pytest.fixture(autouse=True)
def access_code_answers(mock_client: AsyncMock) -> AsyncMock:
    """Answer each access-code message as the cloud does, and refuse as the library does.

    The library refuses to delete when ``codes_on_lock`` is 1 or less, before sending.
    """
    result = load_models(AccessCodeResult, "devices_accesscode_create.json")[0]
    api: AsyncMock = mock_client.access_codes
    for method in (api.create, api.edit, api.enable, api.disable):
        method.return_value = result

    async def _delete(
        device_id: str, slot: int, *, codes_on_lock: int
    ) -> AccessCodeResult:
        if codes_on_lock <= 1:
            raise AccessCodeMinimumError(device_id)
        return result

    api.delete.side_effect = _delete
    return api


def _device_id(hass: HomeAssistant, identifier: str = MOCK_DEVICE_ID) -> str:
    """Return the device registry ID of the entry's device with a Kwikset identifier."""
    [entry] = hass.config_entries.async_entries(DOMAIN)
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, identifier), entry.entry_id
    )
    assert device is not None
    return device.id


async def _call(
    hass: HomeAssistant, service: str, data: dict[str, Any]
) -> ServiceResponse:
    """Call an action on the Lock's device and return its response.

    ``Any``: the call's data, as a script would give it.
    """
    return await hass.services.async_call(
        DOMAIN,
        service,
        {"device_id": _device_id(hass), **data},
        blocking=True,
        return_response=True,
    )


async def _list(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return the Lock's codes as ``list_access_codes`` gives them."""
    response = await _call(hass, "list_access_codes", {})
    assert response is not None
    codes = response["access_codes"]
    assert isinstance(codes, list)
    return [dict(code) for code in codes if isinstance(code, dict)]


async def _create(hass: HomeAssistant, **data: Any) -> ServiceResponse:
    """Create an always-on code named Guest with PIN 1234, unless ``data`` says else."""
    return await _call(
        hass,
        "create_access_code",
        {"code": "1234", "name": "Guest", "schedule_type": "all_day", **data},
    )


async def test_create_takes_the_lowest_free_slot(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """Without a Slot, a code goes in the lowest free one, and is counted and listed."""
    response = await _create(hass)

    assert response == {"token": TOKEN, "slot": 1, "name": "Guest"}
    access_code_answers.create.assert_awaited_once_with(
        MOCK_DEVICE_ID,
        "1234",
        "Guest",
        AccessCodeSchedule(schedule_type=ScheduleType.ALL_DAY),
        1,
    )
    state = hass.states.get(ACCESS_CODES)
    assert state is not None
    assert state.state == "1"
    assert state.attributes["occupied_slots"] == [1]
    codes = await _list(hass)
    assert [
        {
            key: code[key]
            for key in ("slot", "name", "schedule_type", "enabled", "source")
        }
        for code in codes
    ] == [
        {
            "slot": 1,
            "name": "Guest",
            "schedule_type": "all_day",
            "enabled": True,
            "source": "ha",
        }
    ]
    assert codes[0]["created_at"] is not None
    # Slot 0, 0.8's default, also means the lowest free Slot
    assert await _create(hass, slot=0, code="5678") == {
        "token": TOKEN,
        "slot": 2,
        "name": "Guest",
    }
    assert [code["slot"] for code in await _list(hass)] == [1, 2]
    await _create(hass, slot=9, code="2580")
    assert [code["slot"] for code in await _list(hass)] == [1, 2, 9]


@pytest.mark.parametrize(
    ("data", "schedule"),
    [
        (
            {"schedule_type": "all_day"},
            AccessCodeSchedule(schedule_type=ScheduleType.ALL_DAY),
        ),
        (
            {"schedule_type": "one_time_unlimited"},
            AccessCodeSchedule(schedule_type=ScheduleType.ONE_TIME_UNLIMITED),
        ),
        (
            {
                "schedule_type": "date_range",
                "start_date": "2027-01-10",
                "end_date": "2027-01-12",
                "start_time": "08:00",
                "end_time": "18:30",
            },
            AccessCodeSchedule(
                schedule_type=ScheduleType.DATE_RANGE,
                start_hour=8,
                end_hour=18,
                end_minute=30,
                start_year=2027,
                start_month=1,
                start_day=10,
                end_year=2027,
                end_month=1,
                end_day=12,
            ),
        ),
        (
            # Times default to the whole day
            {
                "schedule_type": "date_range",
                "start_date": "2027-01-10",
                "end_date": "2027-01-10",
            },
            AccessCodeSchedule(
                schedule_type=ScheduleType.DATE_RANGE,
                start_year=2027,
                start_month=1,
                start_day=10,
                end_year=2027,
                end_month=1,
                end_day=10,
            ),
        ),
        (
            {
                "schedule_type": "weekly",
                "days_of_week": ["monday", "friday"],
                "start_time": "09:00",
                "end_time": "17:00",
            },
            AccessCodeSchedule(
                schedule_type=ScheduleType.WEEKLY,
                start_hour=9,
                end_hour=17,
                end_minute=0,
                days_of_week=DayOfWeek.MONDAY | DayOfWeek.FRIDAY,
            ),
        ),
        (
            {
                "schedule_type": "one_time_24_hour",
                "start_date": "2027-02-01",
                "start_time": "12:15",
            },
            AccessCodeSchedule(
                schedule_type=ScheduleType.ONE_TIME_24_HOUR,
                start_hour=12,
                start_minute=15,
                start_year=2027,
                start_month=2,
                start_day=1,
            ),
        ),
    ],
    ids=[
        "all_day",
        "one_time_unlimited",
        "date_range",
        "date_range_whole_day",
        "weekly",
        "one_time_24_hour",
    ],
)
async def test_create_with_each_schedule_type(
    hass: HomeAssistant,
    access_code_answers: AsyncMock,
    data: dict[str, Any],
    schedule: AccessCodeSchedule,
) -> None:
    """Each schedule type sends the schedule its fields describe, and is recorded."""
    await _create(hass, **data)

    assert access_code_answers.create.await_args is not None
    assert access_code_answers.create.await_args.args[3] == schedule
    assert (await _list(hass))[0]["schedule_type"] == data["schedule_type"]


@pytest.mark.parametrize(
    ("data", "translation_key"),
    [
        (
            {"schedule_type": "date_range", "start_date": "2027-01-10"},
            "missing_schedule_dates",
        ),
        ({"schedule_type": "one_time_24_hour"}, "missing_schedule_start_date"),
        ({"schedule_type": "weekly"}, "missing_schedule_days"),
        (
            {
                "schedule_type": "date_range",
                "start_date": "2027-01-12",
                "end_date": "2027-01-10",
            },
            "schedule_ends_before_start",
        ),
        (
            {
                "schedule_type": "weekly",
                "days_of_week": ["monday"],
                "start_time": "17:00",
                "end_time": "09:00",
            },
            "schedule_ends_before_start",
        ),
        (
            {"schedule_type": "one_time_24_hour", "start_date": "1999-12-31"},
            "schedule_year_out_of_range",
        ),
        (
            # It would end on 2128-01-01
            {"schedule_type": "one_time_24_hour", "start_date": "2127-12-31"},
            "schedule_year_out_of_range",
        ),
        (
            {
                "schedule_type": "date_range",
                "start_date": "2027-01-01",
                "end_date": "2128-01-01",
            },
            "schedule_year_out_of_range",
        ),
        ({"name": "G"}, "invalid_access_code_name"),
        ({"name": "Fifteen letters"}, "invalid_access_code_name"),
        # Outside the BMP a character counts twice: 8 of them are 16 units
        ({"name": "\U0001f511" * 8}, "invalid_access_code_name"),
    ],
    ids=[
        "date_range_without_end",
        "one_time_24_hour_without_start",
        "weekly_without_days",
        "date_range_ending_first",
        "weekly_ending_first",
        "year_before_2000",
        "one_time_24_hour_ending_after_2127",
        "year_after_2127",
        "name_too_short",
        "name_too_long",
        "name_too_long_in_utf16",
    ],
)
async def test_create_refuses_invalid_input(
    hass: HomeAssistant,
    access_code_answers: AsyncMock,
    data: dict[str, Any],
    translation_key: str,
) -> None:
    """Input a Lock can't take is refused with a translated error; nothing is sent."""
    with pytest.raises(ServiceValidationError) as err:
        await _create(hass, **data)

    assert err.value.translation_key == translation_key
    access_code_answers.create.assert_not_awaited()
    assert await _list(hass) == []


async def test_name_of_14_utf16_units_is_taken(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """Seven characters outside the BMP are 14 units, the most a name may have."""
    await _create(hass, name="\U0001f511" * 7)
    access_code_answers.create.assert_awaited_once()


@pytest.mark.parametrize(
    "data",
    [
        {"code": "123"},
        {"code": "123456789"},
        {"code": "12ab"},
        {"code": "99999912"},
        # Unicode digits match \\d, but a Lock takes only ASCII ones
        {"code": "\uff11\uff12\uff13\uff14"},
        {"code": "\u0661\u0662\u0663\u0664"},
        {"schedule_type": "fortnightly"},
        {"slot": 251},
        {"days_of_week": ["someday"], "schedule_type": "weekly"},
    ],
    ids=[
        "short",
        "long",
        "letters",
        "reserved",
        "fullwidth",
        "arabic_indic",
        "type",
        "slot",
        "day",
    ],
)
async def test_schema_refuses_bad_fields(
    hass: HomeAssistant, access_code_answers: AsyncMock, data: dict[str, Any]
) -> None:
    """The schema refuses a PIN, type, Slot or day no Lock takes."""
    with pytest.raises(probatio.Invalid):
        await _create(hass, **data)
    access_code_answers.create.assert_not_awaited()


def _answer(live_updates: LiveUpdates, *, token: str, slot: int) -> None:
    """Report that the Lock stored the code a create sent, in ``slot``.

    As the Lock does: a ``lockmqresponse`` naming the message's sync token, the Slot
    and status 11, with the Slot's CRC.
    """
    live_updates.push(
        device_event(
            operationtype="SyncAccessCode",
            issyncsuccess="true",
            lockmqresponse=f"{token},0301{slot:02X},11",
            accesscodebyindex=f"ab12{slot:02x}ff",
        )
    )


async def test_code_moves_to_the_slot_the_lock_used(
    hass: HomeAssistant, live_updates: LiveUpdates, access_code_answers: AsyncMock
) -> None:
    """A code the Lock stored in another Slot is recorded there, once."""
    await _create(hass, slot=5)
    _answer(live_updates, token=TOKEN, slot=30)
    await hass.async_block_till_done()

    [code] = await _list(hass)
    assert code["slot"] == 30
    assert code["source"] == "ha"
    state = hass.states.get(ACCESS_CODES)
    assert state is not None
    assert state.state == "1"
    # The PIN moved with it
    await _call(hass, "disable_access_code", {"slot": 30})
    access_code_answers.disable.assert_awaited_once_with(
        MOCK_DEVICE_ID,
        "1234",
        "Guest",
        AccessCodeSchedule(schedule_type=ScheduleType.ALL_DAY),
        30,
    )


async def test_answer_before_the_create_returns_still_moves_the_code(
    hass: HomeAssistant, live_updates: LiveUpdates, access_code_answers: AsyncMock
) -> None:
    """The Lock's answer can arrive while the create is still waiting on the cloud."""
    result = load_models(AccessCodeResult, "devices_accesscode_create.json")[0]

    async def _create_answered_early(*args: Any) -> AccessCodeResult:
        """Deliver the Lock's answer before the cloud's response."""
        _answer(live_updates, token=TOKEN, slot=30)
        return result

    access_code_answers.create.side_effect = _create_answered_early

    response = await _create(hass, slot=5)

    assert response == {"token": TOKEN, "slot": 30, "name": "Guest"}
    assert [(code["slot"], code["source"]) for code in await _list(hass)] == [
        (30, "ha")
    ]


async def test_answer_for_an_unknown_message_moves_nothing(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """An answer naming another sync token leaves the records where they are."""
    await _create(hass, slot=5)
    _answer(live_updates, token="someone-elses-token", slot=30)
    await hass.async_block_till_done()
    # The app's code in 30 is found; the one in 5 stays
    assert [code["slot"] for code in await _list(hass)] == [5, 30]


@pytest.mark.parametrize(
    "response",
    [
        f"{TOKEN},03011E,15",  # an edit's answer
        f"{TOKEN},03011E,19",  # a delete's answer
        f"{TOKEN},03011E,7",  # an error
        f"{TOKEN},,31",  # a proof-of-status answer, with no Slot
        "03011E,11",  # malformed: no sync token
    ],
    ids=["edit", "delete", "error", "no_slot", "malformed"],
)
async def test_only_a_create_answer_moves_a_code(
    hass: HomeAssistant, live_updates: LiveUpdates, response: str
) -> None:
    """An answer that isn't a create's, or that names no Slot or token, moves nothing."""
    await _create(hass, slot=5)
    live_updates.push(
        device_event(operationtype="SyncAccessCode", lockmqresponse=response)
    )
    await hass.async_block_till_done()
    assert [code["slot"] for code in await _list(hass)] == [5]


@pytest.mark.parametrize("code", ["1234", "12345678"], ids=["same", "same_start"])
async def test_create_refuses_a_pin_like_a_recorded_one(
    hass: HomeAssistant, access_code_answers: AsyncMock, code: str
) -> None:
    """A PIN equal to a recorded one, or sharing its first 4 digits, is refused."""
    await _create(hass, slot=3)
    with pytest.raises(ServiceValidationError) as err:
        await _create(hass, code=code)
    assert err.value.translation_key == "access_code_too_similar"
    assert err.value.translation_placeholders == {"slot": "3"}
    assert access_code_answers.create.await_count == 1


async def test_create_allows_a_pin_unlike_the_recorded_ones(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """A PIN that differs in its first 4 digits is sent; app codes have no PIN to match."""
    _found_in_app(live_updates, 7)
    await hass.async_block_till_done()
    await _create(hass, slot=3)

    await _create(hass, code="1235")

    assert [code["slot"] for code in await _list(hass)] == [1, 3, 7]


async def test_create_refuses_a_recorded_slot(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """A Slot that already holds a code is refused; edit replaces a code."""
    await _create(hass, slot=4)
    with pytest.raises(ServiceValidationError) as err:
        await _create(hass, slot=4, code="9876")
    assert err.value.translation_key == "slot_occupied"
    assert access_code_answers.create.await_count == 1


def _found_in_app(live_updates: LiveUpdates, slot: int) -> None:
    """Report a code the app created in ``slot``, as the Lock's sync event does."""
    live_updates.push(
        device_event(
            operationtype="SyncAccessCode", accesscodebyindex=f"ab12{slot:02x}ff"
        )
    )


async def test_create_refuses_when_every_slot_is_recorded(
    hass: HomeAssistant, live_updates: LiveUpdates
) -> None:
    """With all 250 Slots recorded, no code can be added."""
    for slot in range(1, 251):
        _found_in_app(live_updates, slot)
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError) as err:
        await _create(hass)
    assert err.value.translation_key == "no_free_slot"


async def test_creates_at_once_take_different_slots(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """Two creates without a Slot, sent together, never pick the same one."""
    result = load_models(AccessCodeResult, "devices_accesscode_create.json")[0]

    async def _slow_create(*args: Any) -> AccessCodeResult:
        """Answer after yielding, as a request to the cloud does."""
        await asyncio.sleep(0)
        return result

    access_code_answers.create.side_effect = _slow_create
    await asyncio.gather(_create(hass), _create(hass, code="5678"))
    assert sorted(
        call.args[4] for call in access_code_answers.create.await_args_list
    ) == [
        1,
        2,
    ]
    assert [code["slot"] for code in await _list(hass)] == [1, 2]


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (
            CommandFailedError(
                MOCK_DEVICE_ID, "create_access_code", "ACCESS_CODE_LIMIT_EXCEEDED"
            ),
            "command_failed",
        ),
        (KwiksetConnectionError("timed out"), "cannot_connect"),
    ],
)
async def test_create_refused_by_the_cloud_keeps_no_record(
    hass: HomeAssistant,
    access_code_answers: AsyncMock,
    error: Exception,
    translation_key: str,
) -> None:
    """A message the cloud refuses raises, and leaves the records as they were."""
    access_code_answers.create.side_effect = error
    with pytest.raises(HomeAssistantError) as err:
        await _create(hass)
    assert err.value.translation_key == translation_key
    assert await _list(hass) == []


async def test_refused_sign_in_starts_reauth(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    access_code_answers: AsyncMock,
) -> None:
    """Tokens refused after a refresh start reauth, and the action fails."""
    access_code_answers.create.side_effect = ReauthRequiredError("refused")
    with pytest.raises(HomeAssistantError) as err:
        await _create(hass)
    await hass.async_block_till_done()
    assert err.value.translation_key == "reauth_required"
    assert reauth_flows(hass, init_integration) == 1


async def test_edit_replaces_the_record(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """Edit sends every field and turns the code on; the record follows."""
    await _create(hass, slot=3)
    await _call(hass, "disable_access_code", {"slot": 3})

    response = await _call(
        hass,
        "edit_access_code",
        {
            "slot": 3,
            "code": "4321",
            "name": "Plumber",
            "schedule_type": "weekly",
            "days_of_week": "sunday",
        },
    )

    assert response == {"token": TOKEN, "slot": 3, "name": "Plumber"}
    schedule = AccessCodeSchedule(
        schedule_type=ScheduleType.WEEKLY, days_of_week=DayOfWeek.SUNDAY
    )
    access_code_answers.edit.assert_awaited_once_with(
        MOCK_DEVICE_ID, "4321", "Plumber", schedule, 3
    )
    [code] = await _list(hass)
    assert code["name"] == "Plumber"
    assert code["schedule_type"] == "weekly"
    assert code["enabled"] is True
    assert code["source"] == "ha"
    # Disabling now sends the edited PIN and schedule
    await _call(hass, "disable_access_code", {"slot": 3})
    access_code_answers.disable.assert_awaited_with(
        MOCK_DEVICE_ID, "4321", "Plumber", schedule, 3
    )


async def test_edit_of_an_unrecorded_slot_records_it(
    hass: HomeAssistant,
) -> None:
    """Editing a Slot with no record records it with source ha, as 0.8 did."""
    await _call(
        hass,
        "edit_access_code",
        {"slot": 6, "code": "1357", "name": "Old code", "schedule_type": "all_day"},
    )
    [code] = await _list(hass)
    assert code["slot"] == 6
    assert code["source"] == "ha"


async def test_edit_takes_a_code_with_the_reserved_prefix(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """Only a new code may not start with 999999; an existing one can be edited."""
    await _call(
        hass,
        "edit_access_code",
        {"slot": 2, "code": "99999912", "name": "Old code", "schedule_type": "all_day"},
    )
    access_code_answers.edit.assert_awaited_once()


async def test_edit_refused_by_the_cloud_keeps_the_record(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """A refused edit raises and changes no record."""
    await _create(hass, slot=2)
    access_code_answers.edit.side_effect = CommandFailedError(
        MOCK_DEVICE_ID, "edit_access_code", "TIMEOUT"
    )
    with pytest.raises(HomeAssistantError):
        await _call(
            hass,
            "edit_access_code",
            {"slot": 2, "code": "1111", "name": "Changed", "schedule_type": "all_day"},
        )
    assert (await _list(hass))[0]["name"] == "Guest"


async def test_disable_and_enable_use_the_record(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """With only the Slot, the record's PIN, name and whole schedule are sent."""
    await _create(
        hass,
        slot=5,
        schedule_type="date_range",
        start_date="2027-03-01",
        end_date="2027-03-05",
    )
    schedule = AccessCodeSchedule(
        schedule_type=ScheduleType.DATE_RANGE,
        start_year=2027,
        start_month=3,
        start_day=1,
        end_year=2027,
        end_month=3,
        end_day=5,
    )

    response = await _call(hass, "disable_access_code", {"slot": 5})
    assert response == {"token": TOKEN, "slot": 5, "name": "Guest"}
    access_code_answers.disable.assert_awaited_once_with(
        MOCK_DEVICE_ID, "1234", "Guest", schedule, 5
    )
    state = hass.states.get(ACCESS_CODES)
    assert state is not None
    assert state.attributes["access_codes"][0]["enabled"] is False

    await _call(hass, "enable_access_code", {"slot": 5})
    access_code_answers.enable.assert_awaited_once_with(
        MOCK_DEVICE_ID, "1234", "Guest", schedule, 5
    )
    assert (await _list(hass))[0]["enabled"] is True


async def test_enable_with_fields_replaces_the_recorded_ones(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """A name or schedule given in the call is sent and recorded instead."""
    await _create(hass, slot=5)
    await _call(
        hass,
        "enable_access_code",
        {
            "slot": 5,
            "name": "Renamed",
            "schedule_type": "one_time_24_hour",
            "start_date": "2027-04-01",
        },
    )
    assert access_code_answers.enable.await_args is not None
    _, code, name, schedule, _ = access_code_answers.enable.await_args.args
    assert (code, name) == ("1234", "Renamed")
    assert schedule.schedule_type is ScheduleType.ONE_TIME_24_HOUR
    assert schedule.start_date == date(2027, 4, 1)
    assert (await _list(hass))[0]["schedule_type"] == "one_time_24_hour"


async def test_enable_a_code_found_from_the_app_needs_its_pin(
    hass: HomeAssistant, live_updates: LiveUpdates, access_code_answers: AsyncMock
) -> None:
    """A code with no PIN on record is refused until the call gives the PIN."""
    _found_in_app(live_updates, 7)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "enable_access_code", {"slot": 7})
    assert err.value.translation_key == "access_code_not_recorded"
    access_code_answers.enable.assert_not_awaited()

    await _call(hass, "enable_access_code", {"slot": 7, "code": "8642"})
    # No name or schedule on record: a name from the Slot, and always on
    access_code_answers.enable.assert_awaited_once_with(
        MOCK_DEVICE_ID,
        "8642",
        "Code 7",
        AccessCodeSchedule(schedule_type=ScheduleType.ALL_DAY),
        7,
    )
    [code] = await _list(hass)
    assert code["source"] == "device"
    assert code["name"] == "Code 7"


async def test_disable_refused_by_the_cloud_keeps_the_record(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """A refused disable raises and leaves the code recorded as on."""
    await _create(hass, slot=1)
    access_code_answers.disable.side_effect = CommandFailedError(
        MOCK_DEVICE_ID, "disable_access_code", "TIMEOUT"
    )
    with pytest.raises(HomeAssistantError):
        await _call(hass, "disable_access_code", {"slot": 1})
    assert (await _list(hass))[0]["enabled"] is True


async def _create_stored(
    hass: HomeAssistant, live_updates: LiveUpdates, slot: int, **data: Any
) -> None:
    """Create a code in ``slot`` and report that the Lock stored it there."""
    await _create(hass, slot=slot, **data)
    _answer(live_updates, token=TOKEN, slot=slot)
    await hass.async_block_till_done()


async def test_delete_passes_the_count_and_drops_the_record(
    hass: HomeAssistant, live_updates: LiveUpdates, access_code_answers: AsyncMock
) -> None:
    """Delete tells the library how many codes the Lock holds, then drops the record."""
    await _create_stored(hass, live_updates, 1)
    await _create_stored(hass, live_updates, 2, code="5678")

    response = await _call(hass, "delete_access_code", {"slot": 2})

    assert response == {"slot": 2}
    access_code_answers.delete.assert_awaited_once_with(
        MOCK_DEVICE_ID, 2, codes_on_lock=2
    )
    assert [code["slot"] for code in await _list(hass)] == [1]
    state = hass.states.get(ACCESS_CODES)
    assert state is not None
    assert state.state == "1"


async def test_deleting_the_last_code_is_refused(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """The Lock's last code can't be deleted; its record stays."""
    await _create(hass, slot=1)
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "delete_access_code", {"slot": 1})
    assert err.value.translation_key == "cannot_delete_last_access_code"
    assert [code["slot"] for code in await _list(hass)] == [1]


async def test_delete_of_an_unrecorded_slot_counts_it(
    hass: HomeAssistant, live_updates: LiveUpdates, access_code_answers: AsyncMock
) -> None:
    """A Slot with no record still holds a code on the Lock, so it is counted."""
    await _create_stored(hass, live_updates, 1)
    await _call(hass, "delete_access_code", {"slot": 8})
    access_code_answers.delete.assert_awaited_once_with(
        MOCK_DEVICE_ID, 8, codes_on_lock=2
    )


async def test_delete_does_not_count_a_create_still_waiting(
    hass: HomeAssistant, live_updates: LiveUpdates, access_code_answers: AsyncMock
) -> None:
    """A create the Lock hasn't answered may never be stored, so it isn't counted.

    The Lock's one stored code then can't be deleted, as in the app.
    """
    await _create_stored(hass, live_updates, 1)
    await _create(hass, slot=2, code="5678")

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "delete_access_code", {"slot": 1})

    assert err.value.translation_key == "cannot_delete_last_access_code"
    access_code_answers.delete.assert_awaited_once_with(
        MOCK_DEVICE_ID, 1, codes_on_lock=1
    )


def _failed(live_updates: LiveUpdates, answer: str) -> None:
    """Report that the Lock failed to apply a message, as it did live.

    Its answer repeats the message's sync token and bytes, with no status.
    """
    live_updates.push(
        device_event(
            operationtype="SyncAccessCode",
            issyncsuccess="false",
            failurereason="TIMEOUT",
            lockmqresponse=answer,
        )
    )


async def test_failed_create_drops_its_record(
    hass: HomeAssistant, live_updates: LiveUpdates, caplog: pytest.LogCaptureFixture
) -> None:
    """A create the Lock failed to store is no code: its record and count go."""
    await _create(hass, slot=5)

    _failed(live_updates, f"{TOKEN},0001050102")
    await hass.async_block_till_done()

    assert await _list(hass) == []
    state = hass.states.get(ACCESS_CODES)
    assert state is not None
    assert state.state == "0"
    assert "did not store an Access code it was sent (TIMEOUT)" in caplog.text
    # The Slot is free again
    assert (await _create(hass)) == {"token": TOKEN, "slot": 1, "name": "Guest"}


async def test_failed_delete_records_the_code_again(
    hass: HomeAssistant,
    live_updates: LiveUpdates,
    access_code_answers: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """After a delete the Lock failed to apply, its code is still there and counted."""
    await _create_stored(hass, live_updates, 1)
    await _create_stored(hass, live_updates, 30, code="5678")
    await _call(hass, "delete_access_code", {"slot": 30})
    assert [code["slot"] for code in await _list(hass)] == [1]

    # As captured live: the delete's message 05 01 1E, for Slot 30
    _failed(live_updates, "REDACTED-TOKEN-2,05011E")
    await hass.async_block_till_done()

    assert [(code["slot"], code["source"]) for code in await _list(hass)] == [
        (1, "ha"),
        (30, "device"),
    ]
    assert "did not delete the Access code in Slot 30 (TIMEOUT)" in caplog.text


@pytest.mark.parametrize(
    "answer",
    [
        f"{TOKEN},0001050102",  # a sync token no record holds, such as an edit's
        "80653173,051E",  # 0.8's delete, from another client
        "",  # no answer at all
        "someone-elses-token,05zz1E",  # a message that isn't hex
    ],
    ids=["unknown_token", "old_delete", "empty", "not_hex"],
)
async def test_other_failed_sync_changes_no_record(
    hass: HomeAssistant,
    live_updates: LiveUpdates,
    caplog: pytest.LogCaptureFixture,
    answer: str,
) -> None:
    """A failure the records can't be matched to is logged and changes nothing."""
    await _create_stored(hass, live_updates, 1)

    _failed(live_updates, answer)
    await hass.async_block_till_done()

    assert [code["slot"] for code in await _list(hass)] == [1]
    assert "did not apply an Access code change (TIMEOUT)" in caplog.text


async def test_delete_refused_by_the_cloud_keeps_the_record(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """A refused delete raises and keeps the record."""
    await _create(hass, slot=1)
    await _create(hass, slot=2, code="5678")
    access_code_answers.delete.side_effect = CommandFailedError(
        MOCK_DEVICE_ID, "delete_access_code", "TIMEOUT"
    )
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "delete_access_code", {"slot": 2})
    assert err.value.translation_key == "command_failed"
    assert len(await _list(hass)) == 2


async def test_delete_all_access_codes_is_gone(hass: HomeAssistant) -> None:
    """0.8's delete_all_access_codes, which always failed, is not registered."""
    assert not hass.services.has_service(DOMAIN, "delete_all_access_codes")
    assert hass.services.has_service(DOMAIN, "list_access_codes")


@pytest.mark.parametrize(
    "device_id",
    [
        "no-such-device",
        # The Home's own device holds no codes
        pytest.param(MOCK_HOME_ID, id="home"),
    ],
)
async def test_unknown_device_is_refused(
    hass: HomeAssistant, init_integration: MockConfigEntry, device_id: str
) -> None:
    """An action on a device that isn't one of a Home's Locks is refused."""
    if device_id == MOCK_HOME_ID:
        device_id = _device_id(hass, MOCK_HOME_ID)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "list_access_codes",
            {"device_id": device_id},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "device_not_found"


async def test_device_of_another_integration_is_refused(
    hass: HomeAssistant,
) -> None:
    """A device no Kwikset entry holds is refused."""
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "x")}
    )
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "list_access_codes",
            {"device_id": device.id},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "device_not_found"


async def test_unloaded_home_is_refused(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """An action on a Lock whose Home isn't loaded is refused."""
    device_id = _device_id(hass)
    await hass.config_entries.async_unload(init_integration.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "list_access_codes",
            {"device_id": device_id},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "config_entry_not_loaded"


async def _call_home(
    hass: HomeAssistant, service: str, data: dict[str, Any]
) -> ServiceResponse:
    """Call a Shared user action on the Home's entry and return its response.

    ``Any``: the call's data, as a script would give it.
    """
    [entry] = hass.config_entries.async_entries(DOMAIN)
    return await hass.services.async_call(
        DOMAIN,
        service,
        {"config_entry_id": entry.entry_id, **data},
        blocking=True,
        return_response=True,
    )


def _invited(mock_client: AsyncMock) -> None:
    """Make the cloud list a sixth Shared user, as after an invite."""
    users = load_models(SharedUser, "homes_sharedusers.json")
    mock_client.homes.list_shared_users.return_value = [
        *users,
        replace(users[0], email="guest@example.com", shared_with_name="Guest"),
    ]


async def test_invite_member_updates_the_count(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Inviting a member sends their Locks, and the count shows them without a poll."""
    _invited(mock_client)

    response = await _call_home(
        hass,
        "invite_user",
        {
            "email": "guest@example.com",
            "access_level": "member",
            "nickname": "Guest",
            "allowed_devices": [_device_id(hass)],
        },
    )

    assert response == {"email": "guest@example.com", "access_level": "Member"}
    mock_client.homes.invite_user.assert_awaited_once_with(
        MOCK_HOME_ID,
        "guest@example.com",
        AccessLevel.MEMBER,
        "Guest",
        [MOCK_DEVICE_ID],
        access_time=None,
    )
    assert shared_users(hass) == "6"


async def test_invite_admin_by_0_8s_level_name(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """0.8's "Admin" still invites an admin; the library leaves out their Locks."""
    response = await _call_home(
        hass,
        "invite_user",
        {
            "email": "guest@example.com",
            "access_level": "Admin",
            "nickname": "Guest",
            "allowed_devices": _device_id(hass),
        },
    )

    assert response == {"email": "guest@example.com", "access_level": "Admin"}
    assert mock_client.homes.invite_user.await_args is not None
    assert mock_client.homes.invite_user.await_args.args[2] is AccessLevel.ADMIN


@pytest.mark.parametrize(
    ("data", "access_time"),
    [
        (
            {
                "access_time_type": "date_range",
                "start_date": "2027-01-01",
                "end_date": "2027-01-31",
            },
            AccessTime(
                type=AccessTimeType.DATE_RANGE,
                start_date="1798761600",
                end_date="1801353600",
            ),
        ),
        (
            {
                "access_time_type": "weekly",
                "start_time": "09:00",
                "end_time": "17:30",
                "days": ["monday", "Fri", "Mon"],
            },
            AccessTime(
                type=AccessTimeType.WEEKLY,
                start_time="1803891600",
                end_time="1803922200",
                days=["Mon", "Fri"],
            ),
        ),
    ],
    ids=["date_range", "weekly"],
)
async def test_invite_with_an_access_time(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: AsyncMock,
    data: dict[str, Any],
    access_time: AccessTime,
) -> None:
    """A date range sends its dates, and a weekly schedule today's times and its days.

    Dates at midnight UTC and times on today's date in UTC, as 0.8 sent them; days in
    the selector's names or 0.8's short ones, each once.
    """
    freezer.move_to("2027-03-01 12:00:00+00:00")
    await _call_home(
        hass,
        "invite_user",
        {
            "email": "guest@example.com",
            "access_level": "member",
            "nickname": "Guest",
            "allowed_devices": [_device_id(hass)],
            **data,
        },
    )

    assert mock_client.homes.invite_user.await_args is not None
    assert mock_client.homes.invite_user.await_args.kwargs == {
        "access_time": access_time
    }


@pytest.mark.parametrize(
    ("data", "translation_key"),
    [
        ({"access_time_type": "date_range"}, "missing_schedule_dates"),
        (
            {"access_time_type": "date_range", "start_date": "2027-01-01"},
            "missing_schedule_dates",
        ),
        (
            {
                "access_time_type": "date_range",
                "start_date": "2027-01-31",
                "end_date": "2027-01-01",
            },
            "access_time_ends_before_start",
        ),
        (
            {"access_time_type": "weekly", "start_time": "09:00", "end_time": "17:00"},
            "missing_access_time_weekly",
        ),
        (
            {"access_time_type": "weekly", "days": ["Mon"]},
            "missing_access_time_weekly",
        ),
    ],
    ids=[
        "date_range_without_dates",
        "date_range_without_end",
        "date_range_ending_first",
        "weekly_without_days",
        "weekly_without_times",
    ],
)
@pytest.mark.parametrize("service", ["invite_user", "update_user"])
async def test_incomplete_access_time_is_refused(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    service: str,
    data: dict[str, Any],
    translation_key: str,
) -> None:
    """A schedule missing what its type needs is refused, and nothing is sent."""
    with pytest.raises(ServiceValidationError) as err:
        await _call_home(
            hass,
            service,
            {
                "email": "guest@example.com",
                "access_level": "member",
                "allowed_devices": [_device_id(hass)],
                **({"nickname": "Guest"} if service == "invite_user" else {}),
                **data,
            },
        )

    assert err.value.translation_key == translation_key
    mock_client.homes.invite_user.assert_not_awaited()
    mock_client.homes.update_user.assert_not_awaited()


async def test_update_user_sends_the_change(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Updating sends the level, the Locks and the schedule, and reads the list again."""
    mock_client.homes.list_shared_users.reset_mock()

    response = await _call_home(
        hass,
        "update_user",
        {
            "email": "user3@example.com",
            "access_level": "Admin",
            "allowed_devices": [_device_id(hass)],
        },
    )

    assert response == {"email": "user3@example.com", "access_level": "Admin"}
    mock_client.homes.update_user.assert_awaited_once_with(
        MOCK_HOME_ID,
        "user3@example.com",
        access_level=AccessLevel.ADMIN,
        allowed_devices=[MOCK_DEVICE_ID],
        access_time=None,
    )
    mock_client.homes.list_shared_users.assert_awaited_once_with(MOCK_HOME_ID)


async def test_delete_user_updates_the_count(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Removing someone stops sharing with them, and the count drops at once."""
    users = load_models(SharedUser, "homes_sharedusers.json")
    mock_client.homes.list_shared_users.return_value = users[1:]

    response = await _call_home(hass, "delete_user", {"email": "user3@example.com"})

    assert response == {"email": "user3@example.com"}
    mock_client.homes.remove_user.assert_awaited_once_with(
        MOCK_HOME_ID, "user3@example.com"
    )
    assert shared_users(hass) == "4"


async def test_list_users_reads_the_cloud(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Listing returns each Shared user's name, email and level, as 0.8 did.

    Since 0.9 also their state, Locks (as the devices invite_user takes) and schedule
    type. It reads the cloud, so the count also follows what the list now holds.
    """
    _invited(mock_client)
    users_after = mock_client.homes.list_shared_users.return_value
    mock_client.homes.list_shared_users.return_value = [
        *users_after[:-1],
        replace(
            users_after[-1],
            state=UserHomeState.PENDING,
            allowed_devices=["device-0001", "another-homes-lock"],
            access_time=AccessTime(type=AccessTimeType.WEEKLY),
        ),
    ]

    response = await _call_home(hass, "list_users", {})

    assert response is not None
    assert response["total"] == 6
    users = response["users"]
    assert isinstance(users, list)
    assert users[0] == {
        "name": "Name3",
        "email": "user3@example.com",
        "access_level": "Member",
        "state": "enabled",
        "allowed_devices": [_device_id(hass)],
        "access_time_type": "",
    }
    assert users[-1] == {
        "name": "Guest",
        "email": "guest@example.com",
        "access_level": "Member",
        "state": "pending",
        "allowed_devices": [_device_id(hass)],
        "access_time_type": "weekly",
    }
    assert shared_users(hass) == "6"


async def test_list_users_without_a_level_or_name(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """A Shared user the cloud sends without a name or level lists them as empty."""
    mock_client.homes.list_shared_users.return_value = [
        SharedUser.from_api({"email": "guest@example.com"})
    ]

    response = await _call_home(hass, "list_users", {})

    assert response == {
        "users": [
            {
                "name": "",
                "email": "guest@example.com",
                "access_level": "",
                "state": "",
                "allowed_devices": [],
                "access_time_type": "",
            }
        ],
        "total": 1,
    }


async def test_list_users_returns_only_a_response(hass: HomeAssistant) -> None:
    """list_users only returns data, as in 0.8, so a call must ask for the response."""
    [entry] = hass.config_entries.async_entries(DOMAIN)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "list_users",
            {"config_entry_id": entry.entry_id},
            blocking=True,
        )


def _user_calls(hass: HomeAssistant) -> list[tuple[str, dict[str, Any]]]:
    """Return a call of each Shared user action, as (action, data without the entry)."""
    return [
        (
            "invite_user",
            {
                "email": "guest@example.com",
                "access_level": "member",
                "nickname": "Guest",
                "allowed_devices": [_device_id(hass)],
            },
        ),
        (
            "update_user",
            {
                "email": "user3@example.com",
                "access_level": "member",
                "allowed_devices": [_device_id(hass)],
            },
        ),
        ("delete_user", {"email": "user3@example.com"}),
        ("list_users", {}),
    ]


@pytest.mark.parametrize(
    ("error", "translation_key", "reauth"),
    [
        (ApiError(403, None, "forbidden"), "api_error", 0),
        (KwiksetConnectionError("down"), "cannot_connect", 0),
        (ReauthRequiredError("refused"), "reauth_required", 1),
    ],
)
async def test_user_action_refused_by_the_cloud(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    error: Exception,
    translation_key: str,
    reauth: int,
) -> None:
    """Each Shared user action the cloud refuses fails with a translated error.

    The count stays as it was; a refused sign-in also starts reauth.
    """
    homes = mock_client.homes
    for method in (homes.invite_user, homes.update_user, homes.remove_user):
        method.side_effect = error
    for service, data in _user_calls(hass):
        # The coordinator's read of the list fails the same way, and keeps the count
        homes.list_shared_users.side_effect = error
        with pytest.raises(HomeAssistantError) as err:
            await _call_home(hass, service, data)
        assert err.value.translation_key == translation_key, service
    await hass.async_block_till_done()

    assert shared_users(hass) == "5"
    assert reauth_flows(hass, init_integration) == reauth


async def test_change_kept_when_the_list_cannot_be_read_after(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_client: AsyncMock
) -> None:
    """An invite the cloud took succeeds though the list can't be read after it.

    A refused sign-in on that read starts reauth, which reads it again.
    """
    mock_client.homes.list_shared_users.side_effect = ReauthRequiredError("refused")
    name, data = _user_calls(hass)[0]

    response = await _call_home(hass, name, data)
    await hass.async_block_till_done()

    assert response == {"email": "guest@example.com", "access_level": "Member"}
    assert reauth_flows(hass, init_integration) == 1


@pytest.mark.parametrize("service", ["invite_user", "update_user", "delete_user"])
async def test_user_changes_need_an_admin(
    hass: HomeAssistant,
    hass_read_only_user: MockUser,
    mock_client: AsyncMock,
    service: str,
) -> None:
    """Inviting, updating and removing Shared users is for admins only."""
    [entry] = hass.config_entries.async_entries(DOMAIN)
    data = dict(_user_calls(hass))[service]
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {"config_entry_id": entry.entry_id, **data},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    mock_client.homes.invite_user.assert_not_awaited()
    mock_client.homes.update_user.assert_not_awaited()
    mock_client.homes.remove_user.assert_not_awaited()


async def test_unknown_home_is_refused(hass: HomeAssistant) -> None:
    """A config entry ID that isn't a Kwikset Home's is refused."""
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    for entry_id in ("no-such-entry", other.entry_id):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN,
                "list_users",
                {"config_entry_id": entry_id},
                blocking=True,
                return_response=True,
            )
        assert err.value.translation_key == "config_entry_not_found"


async def test_unloaded_home_is_refused_for_users(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A Shared user action on a Home that isn't loaded is refused."""
    await hass.config_entries.async_unload(init_integration.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await _call_home(hass, "list_users", {})
    assert err.value.translation_key == "config_entry_not_loaded"


async def test_allowed_device_must_be_a_lock_of_the_home(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Allowing a device that isn't one of the Home's Locks is refused; nothing is sent.

    The Home's own device, and a device of another integration.
    """
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    foreign = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "x")}
    )
    for device_id in (_device_id(hass, MOCK_HOME_ID), foreign.id, "no-such-device"):
        with pytest.raises(ServiceValidationError) as err:
            await _call_home(
                hass,
                "invite_user",
                {
                    "email": "guest@example.com",
                    "access_level": "member",
                    "nickname": "Guest",
                    "allowed_devices": [device_id],
                },
            )
        assert err.value.translation_key == "device_not_found"
    mock_client.homes.invite_user.assert_not_awaited()


@pytest.mark.parametrize(
    "data",
    [
        {"email": ""},
        {"email": ".."},
        {"email": "guest"},
        {"email": "guest@example.com", "access_level": "owner"},
        {"email": "guest@example.com", "access_time_type": "monthly"},
        {"email": "guest@example.com", "days": ["Someday"]},
    ],
    ids=["empty_email", "dots", "no_at", "level", "access_time_type", "day"],
)
async def test_user_schema_refuses_bad_fields(
    hass: HomeAssistant, mock_client: AsyncMock, data: dict[str, Any]
) -> None:
    """The schema refuses an email, level, schedule type or day the cloud can't take."""
    with pytest.raises(probatio.Invalid):
        await _call_home(
            hass,
            "invite_user",
            {
                "access_level": "member",
                "nickname": "Guest",
                "allowed_devices": [_device_id(hass)],
                **data,
            },
        )
    mock_client.homes.invite_user.assert_not_awaited()


async def test_failed_read_after_a_live_change_keeps_a_newer_count(
    hass: HomeAssistant, mock_client: AsyncMock, live_updates: LiveUpdates
) -> None:
    """A live change's read that fails after an invite's read leaves the invite's count.

    The live change's read starts first and fails last; it has nothing newer to show.
    """
    release = asyncio.Event()
    started = asyncio.Event()

    async def _slow_failure(home_id: str) -> list[SharedUser]:
        started.set()
        await release.wait()
        raise KwiksetConnectionError("down")

    mock_client.homes.list_shared_users.side_effect = _slow_failure
    live_updates.push_home(recorded_home_event("ShareHome"))
    await started.wait()

    mock_client.homes.list_shared_users.side_effect = None
    _invited(mock_client)
    name, data = _user_calls(hass)[0]
    await _call_home(hass, name, data)
    assert shared_users(hass) == "6"

    release.set()
    await hass.async_block_till_done()

    assert shared_users(hass) == "6"


async def _set_autolock(hass: HomeAssistant, **data: Any) -> ServiceResponse:
    """Call the deprecated ``set_autolock`` on the Lock.

    ``Any``: the call's data, as a script would give it.
    """
    return await _call(hass, "set_autolock", data)


@pytest.mark.parametrize(
    ("data", "delay"),
    [
        ({"enabled": True, "delay": "60"}, 60),
        # 0.8's default
        ({"enabled": True}, 30),
    ],
)
async def test_set_autolock_turns_it_on(
    hass: HomeAssistant, mock_client: AsyncMock, data: dict[str, Any], delay: int
) -> None:
    """Turning auto-lock on sends the delay, and the switch and select show it at once."""
    response = await _set_autolock(hass, **data)

    mock_client.commands.set_autolock.assert_awaited_once_with(
        MOCK_DEVICE_ID, True, delay
    )
    assert response == {"enabled": True, "delay": delay}
    switch = hass.states.get("switch.lock_1_auto_lock")
    select = hass.states.get("select.lock_1_auto_lock_delay")
    assert switch is not None
    assert switch.state == "on"
    assert select is not None
    assert select.state == str(delay)


@pytest.mark.parametrize(("data", "delay"), [({}, 300), ({"delay": 15}, 15)])
async def test_set_autolock_turns_it_off(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    live_updates: LiveUpdates,
    data: dict[str, Any],
    delay: int,
) -> None:
    """Turning auto-lock off keeps the Lock's delay, or the one given, as the switch does.

    The response says 0, as 0.8's did.
    """
    live_updates.push(device_event(autolockstate="true", autolockdelay="300"))
    await hass.async_block_till_done()

    response = await _set_autolock(hass, enabled=False, **data)

    mock_client.commands.set_autolock.assert_awaited_once_with(
        MOCK_DEVICE_ID, False, delay
    )
    assert response == {"enabled": False, "delay": 0}


async def test_set_autolock_is_deprecated(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each call logs one warning and raises a warning issue for the Home's entry."""
    await _set_autolock(hass, enabled=True)
    await _set_autolock(hass, enabled=False)

    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING and "set_autolock" in record.getMessage()
    ]
    assert len(warnings) == 2
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_set_autolock_{init_integration.entry_id}"
    )
    assert issue is not None
    assert issue.config_entry_id == init_integration.entry_id
    assert issue.severity is ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.breaks_in_ha_version is None
    assert issue.translation_key == "deprecated_set_autolock"
    assert issue.translation_placeholders == {"version": "0.10.0"}
    assert len(issue_registry.issues) == 1


async def test_set_autolock_refused_by_the_cloud(
    hass: HomeAssistant, mock_client: AsyncMock, issue_registry: ir.IssueRegistry
) -> None:
    """A refused command raises a translated error; the call still raises the issue."""
    mock_client.commands.set_autolock.side_effect = CommandFailedError(
        MOCK_DEVICE_ID, "set_autolock", "Lock is offline"
    )

    with pytest.raises(HomeAssistantError) as raised:
        await _set_autolock(hass, enabled=True)

    assert raised.value.translation_key == "command_failed"
    switch = hass.states.get("switch.lock_1_auto_lock")
    assert switch is not None
    assert switch.state == "off"
    assert len(issue_registry.issues) == 1


async def test_set_autolock_refuses_a_delay_the_picker_lacks(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """Only the app picker's delays are taken, as in 0.8."""
    with pytest.raises(probatio.Invalid):
        await _set_autolock(hass, enabled=True, delay=45)
    mock_client.commands.set_autolock.assert_not_awaited()


async def test_set_autolock_needs_an_admin(
    hass: HomeAssistant, hass_read_only_user: MockUser, mock_client: AsyncMock
) -> None:
    """Changing a Lock's auto-lock is for admins only."""
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "set_autolock",
            {"device_id": _device_id(hass), "enabled": True},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    mock_client.commands.set_autolock.assert_not_awaited()


async def test_set_autolock_refuses_an_unknown_device(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """A device that isn't a Lock of a loaded Home is refused."""
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            DOMAIN,
            "set_autolock",
            {"device_id": "no-such-device", "enabled": True},
            blocking=True,
        )
    assert raised.value.translation_key == "device_not_found"
    mock_client.commands.set_autolock.assert_not_awaited()


async def _get_history(hass: HomeAssistant, **data: Any) -> list[dict[str, Any]]:
    """Call get_history on the Lock's device and return the events it returned.

    ``Any``: the call's data, as a script would give it, and each event's JSON.
    """
    response = await hass.services.async_call(
        DOMAIN,
        "get_history",
        {"device_id": _device_id(hass), **data},
        blocking=True,
        return_response=True,
    )
    assert response is not None
    events = response["events"]
    assert isinstance(events, list)
    assert all(isinstance(event, dict) for event in events)
    return cast(list[dict[str, Any]], events)


async def test_get_history_reads_the_cloud(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """get_history returns a real Lock's history as the app lists it, newest first.

    The cloud listed an unlock above the lock a second after it; the response puts
    the lock first. Who did it is there for the app and the keypad, not at the door.
    """
    mock_client.history.get.return_value = recorded_history()

    events = await _get_history(hass, count=12)

    mock_client.history.get.assert_awaited_with(MOCK_DEVICE_ID, top=12)
    assert len(events) == 12
    assert events[0] == {
        "event": "Unlocked",
        "method": "Manual (Turn Piece, Key)",
        "method_short": "manual",
        "user": None,
        "timestamp": "2026-12-23T12:20:00+00:00",
        "category": "Lock Mechanism",
    }
    assert [(event["event"], event["timestamp"]) for event in events[-2:]] == [
        ("Locked", "2026-12-22T08:57:09+00:00"),
        ("Unlocked", "2026-12-22T08:57:08+00:00"),
    ]
    assert [(event["method_short"], event["user"]) for event in events[1:7]] == [
        ("app", "Name1"),
        ("app", "Name1"),
        ("manual", None),
        ("keypad", None),
        ("keypad", "Name2"),
        ("unknown", None),
    ]


async def test_get_history_default_count(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """get_history asks for 20 events unless told otherwise."""
    await _get_history(hass)

    mock_client.history.get.assert_awaited_with(MOCK_DEVICE_ID, top=20)


async def test_get_history_untimed_event_last(
    hass: HomeAssistant, mock_client: AsyncMock
) -> None:
    """An event the cloud gave no time goes last, with no timestamp."""
    page = recorded_history()
    untimed = HistoryEvent(event="Locked", event_type="Keypad")
    mock_client.history.get.return_value = replace(page, events=[untimed, *page.events])

    events = await _get_history(hass)

    assert events[-1]["timestamp"] is None
    assert events[-1]["method_short"] == "keypad"


@pytest.mark.parametrize("count", [0, 201])
async def test_get_history_count_out_of_range(
    hass: HomeAssistant, mock_client: AsyncMock, count: int
) -> None:
    """A count outside 1 to 200 is refused before the cloud is asked."""
    mock_client.history.get.reset_mock()
    with pytest.raises(probatio.Invalid):
        await _get_history(hass, count=count)
    mock_client.history.get.assert_not_awaited()


async def test_get_history_returns_only_a_response(hass: HomeAssistant) -> None:
    """get_history only returns data, so a call must ask for the response."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "get_history", {"device_id": _device_id(hass)}, blocking=True
        )


async def test_get_history_of_an_unknown_device(hass: HomeAssistant) -> None:
    """get_history on a device that isn't one of a Home's Locks is refused."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "get_history",
            {"device_id": "no-such-device"},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "device_not_found"


@pytest.mark.parametrize(
    ("error", "translation_key", "reauth"),
    [
        (ApiError(500, None, "error"), "api_error", 0),
        (KwiksetConnectionError("down"), "cannot_connect", 0),
        (ReauthRequiredError("refused"), "reauth_required", 1),
    ],
)
async def test_get_history_refused_by_the_cloud(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    error: Exception,
    translation_key: str,
    reauth: int,
) -> None:
    """A history the cloud won't give fails with a translated error.

    A refused sign-in also starts reauth.
    """
    mock_client.history.get.side_effect = error

    with pytest.raises(HomeAssistantError) as err:
        await _get_history(hass)
    await hass.async_block_till_done()

    assert err.value.translation_key == translation_key
    assert reauth_flows(hass, init_integration) == reauth
