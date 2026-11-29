from datetime import date, datetime, time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun import freeze_time
from SimplyTransport.domain.enums import DayOfWeek
from SimplyTransport.domain.realtime.enums import ScheduleRelationship
from SimplyTransport.domain.realtime.realtime_schedule.realtime_schedule_repo import RTStopTimeOverlay
from SimplyTransport.domain.schedule.static_schedule_model import StaticScheduleModel
from SimplyTransport.timescale.services.delays_service import (
    RECORDING_DEDUPE_SECONDS,
    DelaysService,
    delay_recording_cache_key,
    passed_stop_delay_records,
    scheduled_time_window,
    service_dates_running,
)


def _static(*, trip_id: str = "T1", stop_id: str = "S1", arrival: time = time(12, 0), sequence: int = 1):
    route = MagicMock()
    route.short_name = "4"
    stop_time = MagicMock()
    stop_time.arrival_time = arrival
    stop_time.stop_sequence = sequence
    stop = MagicMock()
    stop.id = stop_id
    trip = MagicMock()
    trip.id = trip_id
    return StaticScheduleModel(
        route=route,
        stop_time=stop_time,
        calendar=MagicMock(),
        stop=stop,
        trip=trip,
        is_added_exception=False,
    )


def _overlay(
    *,
    delay: int | None = 360,
    rel: str = ScheduleRelationship.SCHEDULED,
    exact: bool = True,
    sequence: int = 1,
    sole_update: bool = False,
):
    row = SimpleNamespace(
        arrival_delay=delay, departure_delay=delay, schedule_relationship=rel, stop_sequence=sequence
    )
    return RTStopTimeOverlay(row=row, exact_match=exact, sole_update_on_trip=sole_update)  # type: ignore[arg-type]


def _service() -> tuple[DelaysService, dict[str, Any]]:
    static = _static()
    overlay = _overlay()
    deps = {
        "ts_stop_time_repo": AsyncMock(),
        "schedule_service": AsyncMock(),
        "realtime_service": AsyncMock(),
        "redis_cache": AsyncMock(),
    }
    deps["schedule_service"].get_all_schedule_for_day_between_times = AsyncMock(return_value=[static])
    deps["schedule_service"].remove_exceptions_and_inactive_calendars = AsyncMock(return_value=[static])
    deps["schedule_service"].add_in_added_exceptions = AsyncMock(return_value=[static])
    deps["realtime_service"].get_distinct_realtime_trips = AsyncMock(return_value=["T1"])
    deps["realtime_service"].load_recent_rt_overlay_for_schedules = AsyncMock(
        return_value=({}, {("T1", "S1", 1): overlay})
    )
    deps["redis_cache"].check_keys_exist = AsyncMock(return_value={})
    return DelaysService(**deps), deps


def _rows(records: list[tuple[str, Any]]) -> list[Any]:
    return [row for _, row in records]


@freeze_time("2025-03-21 12:08:30")
def test_passed_stop_delay_records_keeps_a_settled_arrival():
    static = _static()
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 1): _overlay(delay=360)})
    assert len(records) == 1
    key, row = records[0]
    assert key == delay_recording_cache_key("T1", 1)
    assert row.stop_id == "S1"
    assert row.route_code == "4"
    assert row.scheduled_time == time(12, 0)
    assert row.delay_in_seconds == 360


@freeze_time("2025-03-21 12:10:30")
def test_passed_stop_delay_records_keeps_stop_passed_a_few_minutes_ago():
    static = _static()
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 1): _overlay(delay=360)})
    assert len(_rows(records)) == 1


@freeze_time("2025-03-21 12:13:30")
def test_passed_stop_delay_records_skips_when_more_than_seven_minutes_past():
    static = _static()
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 1): _overlay(delay=360)})
    assert records == []


@freeze_time("2025-03-21 12:07:30")
def test_passed_stop_delay_records_waits_for_the_arrival_to_settle():
    static = _static()
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 1): _overlay(delay=360)})
    assert records == []


@freeze_time("2025-03-21 12:05:59")
def test_passed_stop_delay_records_skips_stop_not_reached_yet():
    static = _static()
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 1): _overlay(delay=360)})
    assert records == []


@freeze_time("2025-03-21 13:53:00")
def test_passed_stop_delay_records_keeps_buses_more_than_twenty_minutes_late():
    static = _static()
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 1): _overlay(delay=110 * 60)})
    assert [row.delay_in_seconds for row in _rows(records)] == [110 * 60]


def test_scheduled_time_window_reaches_back_past_the_lateness_limit():
    start, end = scheduled_time_window(datetime(2025, 3, 21, 14, 0))
    assert start == datetime(2025, 3, 21, 11, 53)
    assert end == datetime(2025, 3, 21, 14, 20)


@freeze_time("2025-03-21 14:00:00")
@pytest.mark.asyncio
async def test_record_all_delays_loads_schedules_late_enough_to_still_be_passing():
    svc, deps = _service()
    await svc.record_all_delays()
    kwargs = deps["schedule_service"].get_all_schedule_for_day_between_times.await_args.kwargs
    assert kwargs["start_time"] == time(11, 53)
    assert kwargs["end_time"] == time(14, 20)


@freeze_time("2025-03-21 12:02:30")
def test_passed_stop_delay_records_skips_stops_with_no_delay_information():
    static = _static()
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 1): _overlay(delay=None)})
    assert records == []


@freeze_time("2025-03-21 12:02:30")
def test_passed_stop_delay_records_skips_zero_from_a_trip_only_updated_at_its_first_stop():
    static = _static(sequence=12)
    overlay = _overlay(delay=0, exact=False, sequence=1, sole_update=True)
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 12): overlay})
    assert records == []


@freeze_time("2025-03-21 12:02:30")
def test_passed_stop_delay_records_keeps_first_stop_zero_when_the_trip_has_later_updates():
    static = _static(sequence=5)
    overlay = _overlay(delay=0, exact=False, sequence=1, sole_update=False)
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 5): overlay})
    assert [row.delay_in_seconds for row in _rows(records)] == [0]


@freeze_time("2025-03-21 12:02:30")
def test_passed_stop_delay_records_keeps_exact_zero_delays():
    static = _static()
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 1): _overlay(delay=0)})
    assert [row.delay_in_seconds for row in _rows(records)] == [0]


@freeze_time("2025-03-21 12:08:30")
def test_passed_stop_delay_records_keeps_delays_carried_from_later_stops():
    static = _static(sequence=12)
    overlay = _overlay(delay=360, exact=False, sequence=8)
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 12): overlay})
    assert [row.delay_in_seconds for row in _rows(records)] == [360]


@freeze_time("2025-03-21 12:05:30")
def test_passed_stop_delay_records_normalises_day_wrapped_delay():
    static = _static()
    records = passed_stop_delay_records([static], {}, {("T1", "S1", 1): _overlay(delay=180 - 86_400)})
    assert [row.delay_in_seconds for row in _rows(records)] == [180]


@freeze_time("2025-03-21 12:08:30")
def test_passed_stop_delay_records_skips_cancelled_trips():
    static = _static()
    trip = SimpleNamespace(schedule_relationship=ScheduleRelationship.CANCELED)
    records = passed_stop_delay_records(
        [static],
        {"T1": trip},  # type: ignore[dict-item]
        {("T1", "S1", 1): _overlay(delay=360)},
    )
    assert records == []


@freeze_time("2025-03-21 12:02:30")
def test_passed_stop_delay_records_skips_exact_skipped_stops():
    static = _static()
    records = passed_stop_delay_records(
        [static],
        {},
        {("T1", "S1", 1): _overlay(delay=0, rel=ScheduleRelationship.SKIPPED, exact=True)},
    )
    assert records == []


@freeze_time("2025-03-21 12:08:30")
@pytest.mark.asyncio
async def test_record_all_delays_loads_overlay_once():
    svc, deps = _service()
    recorded = await svc.record_all_delays()
    assert recorded == 1
    schedules = deps["schedule_service"].add_in_added_exceptions.return_value
    deps["realtime_service"].load_recent_rt_overlay_for_schedules.assert_awaited_once_with(schedules)
    deps["realtime_service"].get_realtime_schedules_for_static_schedules.assert_not_called()
    inserted = deps["ts_stop_time_repo"].bulk_insert_delay_records.await_args.args[0]
    assert len(inserted) == 1
    assert inserted[0].delay_in_seconds == 360


@freeze_time("2025-03-21 12:08:30")
@pytest.mark.asyncio
async def test_record_all_delays_skips_keys_already_in_redis():
    svc, deps = _service()
    key = delay_recording_cache_key("T1", 1)
    deps["redis_cache"].check_keys_exist = AsyncMock(return_value={key: True})
    recorded = await svc.record_all_delays()
    assert recorded == 0
    inserted = deps["ts_stop_time_repo"].bulk_insert_delay_records.await_args.args[0]
    assert inserted == []
    deps["redis_cache"].set_many_empty_keys.assert_awaited_once_with([], expiration=RECORDING_DEDUPE_SECONDS)


@freeze_time("2025-03-21 12:14:00")
@pytest.mark.asyncio
async def test_record_all_delays_records_zero_when_nothing_has_passed_recently():
    svc, deps = _service()
    recorded = await svc.record_all_delays()
    assert recorded == 0
    inserted = deps["ts_stop_time_repo"].bulk_insert_delay_records.await_args.args[0]
    assert inserted == []


def test_service_dates_running_include_the_previous_day_in_the_early_hours():
    assert service_dates_running(datetime(2025, 3, 21, 0, 30)) == [date(2025, 3, 20), date(2025, 3, 21)]
    assert service_dates_running(datetime(2025, 3, 21, 3, 59)) == [date(2025, 3, 20), date(2025, 3, 21)]
    assert service_dates_running(datetime(2025, 3, 21, 4, 0)) == [date(2025, 3, 21)]


@freeze_time("2025-03-21 00:30:00")
@pytest.mark.asyncio
async def test_record_all_delays_loads_last_nights_trips_after_midnight():
    svc, deps = _service()
    await svc.record_all_delays()
    schedule_service = deps["schedule_service"]
    days = [
        call.kwargs["day"] for call in schedule_service.get_all_schedule_for_day_between_times.await_args_list
    ]
    assert days == [DayOfWeek.THURSDAY, DayOfWeek.FRIDAY]
    dates = [
        call.kwargs["on_date"]
        for call in schedule_service.remove_exceptions_and_inactive_calendars.await_args_list
    ]
    assert dates == [date(2025, 3, 20), date(2025, 3, 21)]
    overlay_schedules = deps["realtime_service"].load_recent_rt_overlay_for_schedules.await_args.args[0]
    assert len(overlay_schedules) == 1


@pytest.mark.asyncio
async def test_cleanup_old_delays_delegates_to_repo():
    svc, deps = _service()
    deps["ts_stop_time_repo"].delete_old_delays = AsyncMock(return_value=4)
    assert await svc.cleanup_old_delays() == 4
    deps["ts_stop_time_repo"].delete_old_delays.assert_awaited_once()
