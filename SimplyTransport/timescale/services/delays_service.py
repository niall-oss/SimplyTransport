from datetime import date, datetime, time, timedelta

from SimplyTransport.domain.realtime.enums import REMOVED_TRIP_RELATIONSHIPS, ScheduleRelationship
from SimplyTransport.domain.realtime.realtime_schedule.realtime_schedule_model import (
    arrived_within,
    real_arrival_time,
    stop_delay_seconds,
)
from SimplyTransport.domain.realtime.realtime_schedule.realtime_schedule_repo import RTStopTimeOverlay
from SimplyTransport.domain.realtime.trip.rt_trip_model import RTTripModel
from SimplyTransport.domain.schedule.static_schedule_model import StaticScheduleModel
from SimplyTransport.domain.services.realtime_service import RealtimeService, provide_realtime_service
from SimplyTransport.lib.cache import RedisService
from SimplyTransport.lib.cache_keys import CacheKeys
from SimplyTransport.lib.constants import CLEANUP_DELAYS_AFTER_DAYS
from SimplyTransport.lib.logging.logging import provide_logger
from SimplyTransport.lib.tracing import CreateSpan, get_app_tracer
from SimplyTransport.timescale.ts_stop_times.ts_stop_time_model import TSStopTimeModel
from sqlalchemy.ext.asyncio import AsyncSession

from ...domain.enums import DayOfWeek
from ...domain.services.schedule_service import ScheduleService, provide_schedule_service
from ..ts_stop_times.ts_stop_time_repo import TSStopTimeRepo

logger = provide_logger(__name__)


# A held bus's prediction keeps sliding forward to "now". Waiting until the arrival has stayed in
# the past for a couple of minutes records the bus once it has really passed, not the first guess.
RECORDING_SETTLE = timedelta(minutes=2)
# Wider than the one-minute run interval so a late run, or a prediction that jumps
# between polls, still catches the stop.
RECORDING_LOOKBACK = timedelta(minutes=5)
# Long enough that a prediction slipping back behind "now" is not recorded twice.
RECORDING_DEDUPE_SECONDS = 3 * 60 * 60
# Bounds on how far a bus's predicted arrival can sit from its scheduled time and still be
# recorded. Fewer than 0.1% of feed updates are later than two hours.
MAX_RECORDED_LATENESS = timedelta(hours=2)
MAX_RECORDED_EARLINESS = timedelta(minutes=20)
FIRST_STOP_SEQUENCE = 1


def is_not_departed_placeholder(overlay: RTStopTimeOverlay, delay_in_seconds: int) -> bool:
    """A zero delay carried forward from a trip whose only update is its first stop.

    Feeds publish this for trips that have not left their first stop yet, so it says nothing
    about when the bus reaches later stops. A trip with further updates is being tracked, and
    its first-stop delay still applies to the stops up to the next update.
    """
    return (
        overlay.sole_update_on_trip
        and not overlay.exact_match
        and overlay.row.stop_sequence <= FIRST_STOP_SEQUENCE
        and delay_in_seconds == 0
    )


# GTFS service days run past midnight (stop times such as 25:30), so the previous service day's
# trips are still running in the early hours.
PREVIOUS_SERVICE_DAY_RUNS_UNTIL = time(4, 0)


def service_dates_running(now: datetime) -> list[date]:
    today = now.date()
    if now.time() < PREVIOUS_SERVICE_DAY_RUNS_UNTIL:
        return [today - timedelta(days=1), today]
    return [today]


def scheduled_time_window(now: datetime) -> tuple[datetime, datetime]:
    """Scheduled arrivals that could have a predicted arrival inside the recording window."""
    return now - RECORDING_SETTLE - RECORDING_LOOKBACK - MAX_RECORDED_LATENESS, now + MAX_RECORDED_EARLINESS


def delay_recording_cache_key(trip_id: str, stop_sequence: int) -> str:
    return CacheKeys.Delays.DELAYS_RECORDING_KEY_TEMPLATE.format(
        trip_id=trip_id,
        stop_sequence=stop_sequence,
    )


def has_settled_in_the_past(arrival: time, now: datetime) -> bool:
    return arrived_within(arrival, RECORDING_SETTLE + RECORDING_LOOKBACK, now) and not arrived_within(
        arrival, RECORDING_SETTLE, now
    )


def passed_stop_delay_records(
    schedules: list[StaticScheduleModel],
    overlay_trips: dict[str, RTTripModel],
    overlay_stop_times: dict[tuple[str, str, int], RTStopTimeOverlay],
    *,
    now: datetime | None = None,
) -> list[tuple[str, TSStopTimeModel]]:
    """Recording cache key and Timescale row for each stop whose real arrival has settled in the past."""
    now = now or datetime.now()
    records: list[tuple[str, TSStopTimeModel]] = []
    for static in schedules:
        trip_id = static.trip.id
        rt_trip = overlay_trips.get(trip_id)
        if rt_trip is not None and rt_trip.schedule_relationship in REMOVED_TRIP_RELATIONSHIPS:
            continue

        overlay = overlay_stop_times.get((trip_id, static.stop.id, static.stop_time.stop_sequence))
        if overlay is None:
            continue
        if overlay.exact_match and overlay.row.schedule_relationship == ScheduleRelationship.SKIPPED:
            continue

        delay_in_seconds = stop_delay_seconds(overlay.row)
        if delay_in_seconds is None or is_not_departed_placeholder(overlay, delay_in_seconds):
            continue
        arrival = real_arrival_time(static.stop_time.arrival_time, delay_in_seconds, now)
        if not has_settled_in_the_past(arrival, now):
            continue

        records.append(
            (
                delay_recording_cache_key(trip_id, static.stop_time.stop_sequence),
                TSStopTimeModel(
                    stop_id=static.stop.id,
                    route_code=static.route.short_name,
                    scheduled_time=static.stop_time.arrival_time,
                    delay_in_seconds=delay_in_seconds,
                ),
            )
        )
    return records


class DelaysService:
    def __init__(
        self,
        ts_stop_time_repo: TSStopTimeRepo,
        schedule_service: ScheduleService,
        realtime_service: RealtimeService,
        redis_cache: RedisService,
    ):
        self.ts_stop_time_repo = ts_stop_time_repo
        self.schedule_service = schedule_service
        self.realtime_service = realtime_service
        self.redis_cache = redis_cache

    @CreateSpan()
    async def record_all_delays(self) -> int:
        """
        Records all delays for the current day within a specific time range.
        Returns:
            int: The number of delays recorded.
        """

        now = datetime.now()
        start_time, end_time = scheduled_time_window(now)
        realtime_trip_ids = await self.realtime_service.get_distinct_realtime_trips()

        schedules: list[StaticScheduleModel] = []
        seen: set[tuple[str, int]] = set()
        for service_date in service_dates_running(now):
            for schedule in await self._schedules_for_service_date(
                service_date, start_time.time(), end_time.time(), realtime_trip_ids
            ):
                key = (schedule.trip.id, schedule.stop_time.stop_sequence)
                if key not in seen:
                    seen.add(key)
                    schedules.append(schedule)
        logger.info(f"Found {len(schedules)} schedules between {start_time} and {end_time}.")

        overlay_trips, overlay_stop_times = await self.realtime_service.load_recent_rt_overlay_for_schedules(
            schedules
        )

        with get_app_tracer().start_as_current_span("DelaysService.build_records"):
            candidates = passed_stop_delay_records(schedules, overlay_trips, overlay_stop_times)

        keys_in_cache = await self.redis_cache.check_keys_exist([key for key, _ in candidates])

        filtered: list[TSStopTimeModel] = []
        keys_to_set: list[str] = []
        for key, row in candidates:
            if keys_in_cache.get(key, False):
                continue
            filtered.append(row)
            keys_to_set.append(key)

        await self.ts_stop_time_repo.bulk_insert_delay_records(filtered, auto_commit=True)
        await self.redis_cache.set_many_empty_keys(keys_to_set, expiration=RECORDING_DEDUPE_SECONDS)
        number_of_delays_recorded = len(keys_to_set)

        logger.info(f"Recorded {number_of_delays_recorded} delays.")
        return number_of_delays_recorded

    async def _schedules_for_service_date(
        self, service_date: date, start_time: time, end_time: time, trips: list[str]
    ) -> list[StaticScheduleModel]:
        schedules = await self.schedule_service.get_all_schedule_for_day_between_times(
            day=DayOfWeek(service_date.weekday()), start_time=start_time, end_time=end_time, trips=trips
        )
        schedules = await self.schedule_service.remove_exceptions_and_inactive_calendars(
            schedules, on_date=service_date
        )
        return await self.schedule_service.add_in_added_exceptions(
            schedules, on_date=service_date, start_time=start_time, end_time=end_time, trips=trips
        )

    async def cleanup_old_delays(self) -> int:
        """
        Cleans up the old delays from the database.
        Returns:
            int: The number of delays deleted.
        """
        cutoff_time = datetime.now() - timedelta(days=CLEANUP_DELAYS_AFTER_DAYS)
        number_of_delays_deleted = await self.ts_stop_time_repo.delete_old_delays(cutoff_time)

        logger.info(f"Deleted {number_of_delays_deleted} delays older than {CLEANUP_DELAYS_AFTER_DAYS} days.")
        return number_of_delays_deleted


async def provide_delays_service(
    timescale_db_session: AsyncSession, db_session: AsyncSession, redis_cache: RedisService
) -> DelaysService:
    """
    Provides a delays service instance.

    Args:
        timescale_db_session (AsyncSession): The timescale database session.
        db_session (AsyncSession): The database session.

    Returns:
        DelaysService: The delays service instance.
    """
    return DelaysService(
        ts_stop_time_repo=TSStopTimeRepo(session=timescale_db_session),
        schedule_service=await provide_schedule_service(db_session=db_session),
        realtime_service=await provide_realtime_service(db_session=db_session),
        redis_cache=redis_cache,
    )
