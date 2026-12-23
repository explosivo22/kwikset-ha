"""Tests for the Access code actions."""

import asyncio
from datetime import date
from typing import Any
from unittest.mock import AsyncMock

from aiokwikset import (
    AccessCodeMinimumError,
    AccessCodeResult,
    AccessCodeSchedule,
    CommandFailedError,
    DayOfWeek,
    KwiksetConnectionError,
    ReauthRequiredError,
    ScheduleType,
)
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.kwikset.const import DOMAIN
from homeassistant.core import HomeAssistant, ServiceResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .common import (
    MOCK_DEVICE_ID,
    MOCK_HOME_ID,
    LiveUpdates,
    device_event,
    load_models,
    reauth_flows,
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


async def test_delete_passes_the_count_and_drops_the_record(
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """Delete tells the library how many codes the Lock holds, then drops the record."""
    await _create(hass, slot=1)
    await _create(hass, slot=2, code="5678")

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
    hass: HomeAssistant, access_code_answers: AsyncMock
) -> None:
    """A Slot with no record still holds a code on the Lock, so it is counted."""
    await _create(hass, slot=1)
    await _call(hass, "delete_access_code", {"slot": 8})
    access_code_answers.delete.assert_awaited_once_with(
        MOCK_DEVICE_ID, 8, codes_on_lock=2
    )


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
