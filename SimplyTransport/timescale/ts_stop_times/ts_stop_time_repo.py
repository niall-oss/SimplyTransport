from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any, cast

from advanced_alchemy.repository import SQLAlchemyAsyncRepository
from litestar.di import NamedDependency
from SimplyTransport.api_contracts.delays_contracts import (
    TSStopTimeDelayAggregated,
    TSStopTimeForGraph,
)
from SimplyTransport.lib.sqlalchemy_bulk import bulk_insert
from sqlalchemy import Date, Select, Time, case, delete, exists, func, literal, literal_column, or_, select
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.sql.elements import ColumnElement

from .ts_stop_time_model import TSStopTimeModel

MAXIMUM_LIMIT = 180
SECONDS_IN_DAY = 86_400
# Timetable revisions move the same bus by up to about a minute and a half. Any wider would
# start to pick up the neighbouring trip on routes that run every three minutes.
SCHEDULE_DRIFT_TOLERANCE = timedelta(seconds=90)


def maximum_timestamp() -> datetime:
    """Cutoff for delay queries: now minus ``MAXIMUM_LIMIT`` days (evaluated per call)."""
    return datetime.now() - timedelta(days=MAXIMUM_LIMIT)


def _recorded_between(start_time: datetime | None, end_time: datetime | None) -> list[ColumnElement[bool]]:
    conditions = [TSStopTimeModel.Timestamp > maximum_timestamp()]
    if start_time:
        conditions.append(TSStopTimeModel.Timestamp >= start_time.replace(tzinfo=None))
    if end_time:
        conditions.append(TSStopTimeModel.Timestamp <= end_time.replace(tzinfo=None))
    return conditions


def _shifted(scheduled_time: time, delta: timedelta) -> time:
    return (datetime.combine(date(2000, 1, 2), scheduled_time) + delta).time()


def _scheduled_near(scheduled_time: time) -> ColumnElement[bool]:
    earliest = _shifted(scheduled_time, -SCHEDULE_DRIFT_TOLERANCE)
    latest = _shifted(scheduled_time, SCHEDULE_DRIFT_TOLERANCE)
    if earliest > latest:
        return or_(TSStopTimeModel.scheduled_time >= earliest, TSStopTimeModel.scheduled_time <= latest)
    return TSStopTimeModel.scheduled_time.between(earliest, latest)


def _seconds_from(scheduled_time: time) -> ColumnElement[Any]:
    seconds = func.abs(func.extract("epoch", TSStopTimeModel.scheduled_time - literal(scheduled_time)))
    return func.least(seconds, SECONDS_IN_DAY - seconds)


def _scheduled_date() -> ColumnElement[Any]:
    """Date of the scheduled stop time, so a late bus recorded after midnight stays on its own day."""
    scheduled_at = TSStopTimeModel.Timestamp - TSStopTimeModel.delay_in_seconds * literal_column(
        "interval '1 second'"
    )
    shift = TSStopTimeModel.scheduled_time - sql_cast(scheduled_at, Time)
    return sql_cast(scheduled_at, Date) + case(
        (shift > literal_column("interval '12 hours'"), -1),
        (shift < literal_column("interval '-12 hours'"), 1),
        else_=0,
    )


def _weekday() -> ColumnElement[Any]:
    return func.extract("isodow", _scheduled_date())


def _runs_on_the_same_days_as(
    route_code: str,
    stop_id: str,
    scheduled_time: time,
    start_time: datetime | None,
    end_time: datetime | None,
) -> ColumnElement[bool]:
    """Readings on the weekdays the exact scheduled time usually runs on.

    Weekday, Saturday and Sunday timetables often put different buses within a minute of each
    other. A weekday with under a quarter of the busiest weekday's readings (a bank holiday, say)
    does not count. With no exact readings yet, such as on the first day of a new timetable, every
    day matches.
    """
    exact_readings = (
        select(_weekday().label("weekday"))
        .where(
            TSStopTimeModel.route_code == route_code,
            TSStopTimeModel.stop_id == stop_id,
            TSStopTimeModel.scheduled_time == scheduled_time,
            *_recorded_between(start_time, end_time),
        )
        .subquery()
    )
    exact_days = (
        select(exact_readings.c.weekday, func.count().label("readings"))
        .group_by(exact_readings.c.weekday)
        .cte("exact_days")
    )
    busiest = select(func.max(exact_days.c.readings)).scalar_subquery()
    usual_days = select(exact_days.c.weekday).where(exact_days.c.readings * 4 >= busiest)
    return or_(~exists(select(exact_days.c.weekday)), _weekday().in_(usual_days))


def nearest_reading_per_day(
    route_code: str,
    stop_id: str,
    scheduled_time: time,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> Select[TSStopTimeModel]:
    """One reading per scheduled day: the one scheduled closest to ``scheduled_time``.

    Matching within a tolerance keeps the history of a service when a timetable revision shifts
    its scheduled time by a few seconds. Only days the service usually runs on are included.
    """
    day = _scheduled_date()
    return (
        select(TSStopTimeModel)
        .where(
            TSStopTimeModel.route_code == route_code,
            TSStopTimeModel.stop_id == stop_id,
            _scheduled_near(scheduled_time),
            *_recorded_between(start_time, end_time),
            _runs_on_the_same_days_as(route_code, stop_id, scheduled_time, start_time, end_time),
        )
        .ext(distinct_on(day))
        .order_by(day, _seconds_from(scheduled_time), TSStopTimeModel.Timestamp.desc())
    )


def _delay_statistics(delay: ColumnElement[Any] | InstrumentedAttribute[int]) -> list[ColumnElement[Any]]:
    return [
        func.avg(delay).label("avg_delay"),
        func.max(delay).label("max_delay"),
        func.min(delay).label("min_delay"),
        func.stddev(delay).label("stddev_delay"),
        func.percentile_cont(0.5).within_group(delay).label("p50_delay"),
        func.percentile_cont(0.75).within_group(delay).label("p75_delay"),
        func.percentile_cont(0.9).within_group(delay).label("p90_delay"),
        func.count().label("samples"),
    ]


class TSStopTimeRepo(SQLAlchemyAsyncRepository[TSStopTimeModel]):  # type: ignore
    """TSStopTime repository."""

    async def get_aggregated_delay_on_stop_on_route_on_time(
        self,
        route_code: str,
        stop_id: str | None = None,
        scheduled_time: time | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> TSStopTimeDelayAggregated | None:
        """
        Delay statistics for a route, optionally narrowed to one stop and scheduled time.

        With both a stop and a scheduled time the statistics cover the nearest reading per day
        (see ``nearest_reading_per_day``). Returns None when there are no samples.
        """
        if stop_id and scheduled_time:
            matched = nearest_reading_per_day(route_code, stop_id, scheduled_time, start_time, end_time)
            statement = select(*_delay_statistics(matched.subquery().c.delay_in_seconds))
        else:
            conditions = [TSStopTimeModel.route_code == route_code, *_recorded_between(start_time, end_time)]
            if stop_id:
                conditions.append(TSStopTimeModel.stop_id == stop_id)
            if scheduled_time:
                conditions.append(TSStopTimeModel.scheduled_time == scheduled_time)
            statement = select(*_delay_statistics(TSStopTimeModel.delay_in_seconds)).where(*conditions)

        row = (await self.session.execute(statement)).one_or_none()

        if row and row.samples > 0:
            return TSStopTimeDelayAggregated(
                avg=int(row.avg_delay),
                max=int(row.max_delay),
                min=int(row.min_delay),
                standard_deviation=round(float(row.stddev_delay), 2) if row.stddev_delay is not None else 0.0,
                p50=int(row.p50_delay),
                p75=int(row.p75_delay),
                p90=int(row.p90_delay),
                samples=row.samples,
            )

        return None

    async def get_delay_on_stop_on_route_on_time(
        self,
        route_code: str,
        stop_id: str,
        scheduled_time: time,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list[TSStopTimeModel]:
        """The nearest reading per day for a stop, route and scheduled time, newest first."""
        matched = aliased(
            TSStopTimeModel,
            nearest_reading_per_day(route_code, stop_id, scheduled_time, start_time, end_time).subquery(),
        )
        statement = select(matched).order_by(matched.Timestamp.desc()).limit(MAXIMUM_LIMIT)
        result = await self.session.execute(statement)
        return list(result.scalars().all())

    async def get_truncated_delay_on_stop_on_route_on_time(
        self,
        route_code: str,
        stop_id: str,
        scheduled_time: time,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list[TSStopTimeForGraph]:
        """Timestamp and delay of the nearest reading per day, newest first."""
        matched = nearest_reading_per_day(
            route_code, stop_id, scheduled_time, start_time, end_time
        ).subquery()
        statement = (
            select(matched.c.Timestamp, matched.c.delay_in_seconds)
            .order_by(matched.c.Timestamp.desc())
            .limit(MAXIMUM_LIMIT)
        )
        result = await self.session.execute(statement)
        return [TSStopTimeForGraph(timestamp=row[0], delay_in_seconds=row[1]) for row in result.all()]

    async def delete_old_delays(self, cutoff_time: datetime) -> int:
        """
        Deletes old delays from the database.
        Args:
            cutoff_time (datetime): The cutoff time for deleting delays.
        Returns:
            int: The number of delays deleted.
        """

        statement = delete(TSStopTimeModel).where(TSStopTimeModel.Timestamp < cutoff_time)
        result = cast(
            CursorResult[Any],
            await self.session.execute(statement),
        )
        await self.session.commit()
        return result.rowcount or 0

    async def get_delay_record_counts_for_last_n_hours(self, hours: int) -> dict[str, int | None]:
        """Returns the number of delay records for the last N hours."""

        cutoff_time = datetime.now() - timedelta(hours=hours)
        if hours < 25:
            key = f"Last {hours} Hours"
        else:
            key = f"Last {hours // 24} Days"

        statement = select(func.count()).where(TSStopTimeModel.Timestamp > cutoff_time)
        result = await self.session.execute(statement)
        return {key: result.scalar()}

    async def get_total_delay_record_count(self) -> int:
        """Returns the total number of delay records."""
        statement = select(func.count()).select_from(TSStopTimeModel)
        result = await self.session.execute(statement)
        return result.scalar() or 0

    async def bulk_insert_delay_records(
        self,
        rows: Sequence[TSStopTimeModel],
        *,
        auto_commit: bool = True,
    ) -> None:
        if not rows:
            return
        # Core INSERT does not apply ORM column defaults; Timestamp is often unset until flush.
        recorded_at = datetime.now()
        dict_rows = [
            {
                "Timestamp": row.Timestamp if row.Timestamp is not None else recorded_at,
                "stop_id": row.stop_id,
                "route_code": row.route_code,
                "scheduled_time": row.scheduled_time,
                "delay_in_seconds": row.delay_in_seconds,
            }
            for row in rows
        ]
        await bulk_insert(
            self.session,
            TSStopTimeModel,
            dict_rows,
            auto_commit=auto_commit,
        )

    model_type = TSStopTimeModel


async def provide_ts_stop_time_repo(
    timescale_db_session: NamedDependency[AsyncSession],
) -> TSStopTimeRepo:
    """This provides the TSStopTime repository."""

    return TSStopTimeRepo(session=timescale_db_session)
