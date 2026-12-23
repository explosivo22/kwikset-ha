"""Tests for the Access code records and their Store."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

from aiokwikset import AccessCodeSchedule, DayOfWeek, ScheduleType
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.kwikset.access_codes import (
    STORAGE_KEY,
    STORAGE_VERSION,
    AccessCodeRecord,
    AccessCodeSource,
    AccessCodeStore,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .common import MOCK_DEVICE_ID

# A record as 0.8 stored it (Store v1)
V1_RECORD = {
    "slot": 3,
    "name": "Dog walker",
    "code": "135790",
    "schedule_type": "all_day",
    "enabled": False,
    "source": "ha",
    "created_at": "2026-01-02T03:04:05+00:00",
    "last_updated": "2026-01-03T03:04:05+00:00",
}


async def test_v1_store_migrates_and_drops_pending_slot_0(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """0.8's records load as v2; its slot-0 "pending" entries are dropped."""
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            MOCK_DEVICE_ID: {
                "0": {**V1_RECORD, "slot": 0, "name": "Pending"},
                "3": V1_RECORD,
            }
        },
    }
    store = AccessCodeStore(hass)
    await store.async_load()

    assert store.records(MOCK_DEVICE_ID) == {
        3: AccessCodeRecord(
            slot=3,
            name="Dog walker",
            code="135790",
            schedule_type=ScheduleType.ALL_DAY,
            schedule=None,
            enabled=False,
            source=AccessCodeSource.HA,
            created_at=dt_util.parse_datetime("2026-01-02T03:04:05+00:00"),
            last_updated=dt_util.parse_datetime("2026-01-03T03:04:05+00:00"),
        )
    }
    # The next write saves the migrated data as v2
    await store.async_remove_record(MOCK_DEVICE_ID, 99)
    await hass.async_block_till_done()
    assert hass_storage[STORAGE_KEY]["version"] == STORAGE_VERSION == 2
    assert list(hass_storage[STORAGE_KEY]["data"][MOCK_DEVICE_ID]) == ["3"]


async def test_unreadable_records_are_skipped(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """A record with a bad slot, type or schedule is left out, not fatal."""
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            MOCK_DEVICE_ID: {
                "251": {**V1_RECORD, "slot": 251},
                "4": {**V1_RECORD, "slot": "four"},
                "5": {**V1_RECORD, "slot": 5, "schedule_type": "fortnightly"},
                "6": {
                    **V1_RECORD,
                    "slot": 6,
                    "schedule_type": "weekly",
                    "schedule": {"schedule_type": "weekly", "start_hour": 99},
                },
                "7": {**V1_RECORD, "slot": 7, "source": "ha", "created_at": None},
            },
            "not-a-lock": "garbage",
        },
    }
    store = AccessCodeStore(hass)
    await store.async_load()

    records = store.records(MOCK_DEVICE_ID)
    assert list(records) == [5, 7]
    assert records[5].schedule_type is ScheduleType.UNKNOWN
    assert records[7].created_at is None
    assert store.records("not-a-lock") == {}


async def test_records_round_trip_through_the_store(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """A saved record, schedule included, loads back the same."""
    record = AccessCodeRecord(
        slot=2,
        name="Cleaner",
        code="2468",
        schedule_type=ScheduleType.WEEKLY,
        schedule=AccessCodeSchedule(
            schedule_type=ScheduleType.WEEKLY,
            start_hour=9,
            end_hour=17,
            end_minute=30,
            days_of_week=DayOfWeek.MONDAY | DayOfWeek.FRIDAY,
        ),
        enabled=True,
        source=AccessCodeSource.HA,
        created_at=dt_util.utcnow(),
        last_updated=dt_util.utcnow(),
    )
    store = AccessCodeStore(hass)
    await store.async_load()
    await store.async_save_record(MOCK_DEVICE_ID, record)

    reloaded = AccessCodeStore(hass)
    await reloaded.async_load()
    assert reloaded.records(MOCK_DEVICE_ID) == {2: record}


@pytest.mark.parametrize(
    ("taken", "expected"),
    [([], 1), ([1, 2, 4], 3), (list(range(1, 251)), None)],
)
async def test_lowest_free_slot(
    hass: HomeAssistant, taken: list[int], expected: int | None
) -> None:
    """A new code takes the lowest Slot no record holds; none is left past 250."""
    store = AccessCodeStore(hass)
    await store.async_load()
    for slot in taken:
        store.async_discover(MOCK_DEVICE_ID, slot)
    assert store.lowest_free_slot(MOCK_DEVICE_ID) == expected


async def test_codes_on_lock_counts_the_slot_being_deleted(hass: HomeAssistant) -> None:
    """The count includes the Slot being deleted even when no record holds it."""
    store = AccessCodeStore(hass)
    await store.async_load()
    store.async_discover(MOCK_DEVICE_ID, 1)
    assert store.codes_on_lock(MOCK_DEVICE_ID, 1) == 1
    assert store.codes_on_lock(MOCK_DEVICE_ID, 9) == 2


async def test_discovery_records_only_new_slots(hass: HomeAssistant) -> None:
    """A Slot found on the Lock is recorded once, with source device; 0 and 251 aren't."""
    store = AccessCodeStore(hass)
    await store.async_load()
    assert store.async_discover(MOCK_DEVICE_ID, 5)
    assert not store.async_discover(MOCK_DEVICE_ID, 5)
    assert not store.async_discover(MOCK_DEVICE_ID, 0)
    assert not store.async_discover(MOCK_DEVICE_ID, 251)
    record = store.records(MOCK_DEVICE_ID)[5]
    assert record.source is AccessCodeSource.LOCK
    assert record.code is None
    assert record.schedule_type is ScheduleType.UNKNOWN


def _created(slot: int, token: str = "token-1") -> AccessCodeRecord:
    """Return the record of a code Home Assistant created with a message's sync token."""
    return AccessCodeRecord(
        slot=slot,
        name="Guest",
        code="1234",
        schedule_type=ScheduleType.ALL_DAY,
        source=AccessCodeSource.HA,
        sync_token=token,
    )


async def test_reported_slot_moves_the_record(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The Lock's answer to a create moves the record to the Slot it used.

    A record found in that Slot meanwhile was the same code, so it is replaced.
    """
    store = AccessCodeStore(hass)
    await store.async_load()
    await store.async_save_record(MOCK_DEVICE_ID, _created(5))
    store.async_discover(MOCK_DEVICE_ID, 30)

    assert store.async_slot_reported(MOCK_DEVICE_ID, "token-1", 30)

    records = store.records(MOCK_DEVICE_ID)
    assert list(records) == [30]
    assert records[30].source is AccessCodeSource.HA
    assert records[30].code == "1234"
    # Reported again, it changes nothing
    assert not store.async_slot_reported(MOCK_DEVICE_ID, "token-1", 30)
    # The move is written, after the delay that gathers discovered codes
    freezer.tick(timedelta(seconds=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    reloaded = AccessCodeStore(hass)
    await reloaded.async_load()
    assert list(reloaded.records(MOCK_DEVICE_ID)) == [30]


@pytest.mark.parametrize("slot", [0, 251])
async def test_reported_slot_outside_the_range_is_ignored(
    hass: HomeAssistant, slot: int
) -> None:
    """A Slot no app would use moves nothing."""
    store = AccessCodeStore(hass)
    await store.async_load()
    await store.async_save_record(MOCK_DEVICE_ID, _created(5))
    assert not store.async_slot_reported(MOCK_DEVICE_ID, "token-1", slot)
    assert list(store.records(MOCK_DEVICE_ID)) == [5]


async def test_slot_reported_before_the_record_is_kept_for_it(
    hass: HomeAssistant,
) -> None:
    """An answer that beats the create's own response places the record when saved."""
    store = AccessCodeStore(hass)
    await store.async_load()
    assert not store.async_slot_reported(MOCK_DEVICE_ID, "token-1", 30)

    saved = await store.async_save_record(MOCK_DEVICE_ID, _created(5))

    assert saved.slot == 30
    assert list(store.records(MOCK_DEVICE_ID)) == [30]
    # Used once: another record with the same token isn't moved again
    assert (await store.async_save_record(MOCK_DEVICE_ID, _created(6))).slot == 6


async def test_answer_swaps_with_a_code_still_waiting_for_its_own(
    hass: HomeAssistant,
) -> None:
    """A code moved onto another unanswered create's Slot trades places with it.

    The Lock holds a code HA hasn't seen in Slot 1: A asked for 1 and went to 2, B
    asked for 2 and went to 3. Both PINs survive both answers.
    """
    store = AccessCodeStore(hass)
    await store.async_load()
    await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(1, "a"), code="1111")
    )
    await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(2, "b"), code="2222")
    )

    assert store.async_slot_reported(MOCK_DEVICE_ID, "a", 2)
    assert store.async_slot_reported(MOCK_DEVICE_ID, "b", 3)

    records = store.records(MOCK_DEVICE_ID)
    assert {slot: record.code for slot, record in records.items()} == {
        2: "1111",
        3: "2222",
    }
    # Answered, so a later answer naming the same token moves nothing
    assert all(record.sync_token is None for record in records.values())


async def test_create_saved_onto_a_confirmed_code_waits_elsewhere(
    hass: HomeAssistant,
) -> None:
    """A create whose Slot an answer filled meanwhile is kept apart until its own.

    A asked for 1 and the Lock confirmed 2; B, chosen while A still sat in 1, asked
    for 2. B can't be in 2, so it waits in the lowest free Slot for its answer.
    """
    store = AccessCodeStore(hass)
    await store.async_load()
    await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(1, "a"), code="1111")
    )
    store.async_slot_reported(MOCK_DEVICE_ID, "a", 2)

    saved = await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(2, "b"), code="2222")
    )

    assert saved.slot == 1
    assert store.records(MOCK_DEVICE_ID)[2].code == "1111"
    store.async_slot_reported(MOCK_DEVICE_ID, "b", 3)
    assert {
        slot: record.code for slot, record in store.records(MOCK_DEVICE_ID).items()
    } == {2: "1111", 3: "2222"}


async def test_answer_replaces_a_confirmed_code_in_its_slot(
    hass: HomeAssistant,
) -> None:
    """The Lock's answer is the truth: a confirmed code recorded in that Slot is gone."""
    store = AccessCodeStore(hass)
    await store.async_load()
    await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(9, "old"), code="9999", sync_token=None)
    )
    await store.async_save_record(MOCK_DEVICE_ID, _created(5))

    assert store.async_slot_reported(MOCK_DEVICE_ID, "token-1", 9)

    assert {
        slot: record.code for slot, record in store.records(MOCK_DEVICE_ID).items()
    } == {9: "1234"}


async def test_early_answer_onto_a_waiting_code_swaps_it_out(
    hass: HomeAssistant,
) -> None:
    """An early answer naming a Slot that a waiting create holds moves that one aside."""
    store = AccessCodeStore(hass)
    await store.async_load()
    await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(2, "b"), code="2222")
    )
    store.async_slot_reported(MOCK_DEVICE_ID, "a", 2)

    saved = await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(1, "a"), code="1111")
    )

    assert saved.slot == 2
    assert {
        slot: record.code for slot, record in store.records(MOCK_DEVICE_ID).items()
    } == {1: "2222", 2: "1111"}


async def test_waiting_code_moves_to_the_lowest_free_slot_when_its_swap_is_taken(
    hass: HomeAssistant,
) -> None:
    """A swapped-out create goes to the lowest free Slot if the one vacated is held."""
    store = AccessCodeStore(hass)
    await store.async_load()
    await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(2, "b"), code="2222")
    )
    store.async_discover(MOCK_DEVICE_ID, 3)
    store.async_slot_reported(MOCK_DEVICE_ID, "a", 2)

    await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(3, "a"), code="1111")
    )

    assert {
        slot: record.code for slot, record in store.records(MOCK_DEVICE_ID).items()
    } == {1: "2222", 2: "1111", 3: None}


async def test_waiting_code_with_no_free_slot_is_dropped_with_a_warning(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """With every Slot held, a swapped-out create has nowhere to wait."""
    store = AccessCodeStore(hass)
    await store.async_load()
    await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(2, "b"), code="2222")
    )
    for slot in range(1, 251):
        store.async_discover(MOCK_DEVICE_ID, slot)
    store.async_slot_reported(MOCK_DEVICE_ID, "a", 2)

    await store.async_save_record(
        MOCK_DEVICE_ID, replace(_created(1, "a"), code="1111")
    )

    assert store.records(MOCK_DEVICE_ID)[2].code == "1111"
    assert "2222" not in {
        record.code for record in store.records(MOCK_DEVICE_ID).values()
    }
    assert "No free Slot left" in caplog.text


async def test_oldest_early_answer_is_forgotten_past_16(hass: HomeAssistant) -> None:
    """Only a Lock's 16 latest early answers are kept."""
    store = AccessCodeStore(hass)
    await store.async_load()
    for number in range(17):
        store.async_slot_reported(MOCK_DEVICE_ID, f"token-{number}", 30 + number)

    forgotten = await store.async_save_record(MOCK_DEVICE_ID, _created(5, "token-0"))
    kept = await store.async_save_record(MOCK_DEVICE_ID, _created(6, "token-16"))

    assert (forgotten.slot, kept.slot) == (5, 46)
