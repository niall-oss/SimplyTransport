from datetime import datetime, time, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun import freeze_time
from SimplyTransport.timescale.ts_stop_times.ts_stop_time_repo import (
    TSStopTimeRepo,
    maximum_timestamp,
    nearest_reading_per_day,
)


def _repo(session: AsyncMock) -> TSStopTimeRepo:
    repo = TSStopTimeRepo.__new__(TSStopTimeRepo)
    repo.session = session
    return repo


@freeze_time("2026-06-01 12:00:00")
def test_maximum_timestamp_is_computed_from_now():
    assert maximum_timestamp() == datetime(2026, 6, 1, 12, 0, 0) - timedelta(days=180)


@pytest.mark.asyncio
async def test_delete_old_delays_deletes_by_timestamp():
    session = AsyncMock()
    result = MagicMock()
    result.rowcount = 5
    session.execute = AsyncMock(return_value=result)
    session.commit = AsyncMock()
    repo = _repo(session)
    deleted = await repo.delete_old_delays(datetime(2020, 1, 1))
    assert deleted == 5
    session.execute.assert_awaited_once()
    session.commit.assert_awaited_once()
    compiled = session.execute.await_args.args[0].compile()
    sql = str(compiled)
    assert "DELETE FROM ts_stop_times" in sql
    assert 'ts_stop_times."Timestamp" <' in sql
    assert "id IN" not in sql
    assert datetime(2020, 1, 1) in compiled.params.values()


@pytest.mark.asyncio
async def test_bulk_insert_delay_records_noops_on_empty():
    session = AsyncMock()
    repo = _repo(session)
    await repo.bulk_insert_delay_records([])
    session.execute.assert_not_called()


def _postgres_sql(statement) -> str:
    from sqlalchemy.dialects import postgresql

    return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_nearest_reading_per_day_keeps_one_reading_per_day_within_the_tolerance():
    sql = _postgres_sql(nearest_reading_per_day("15", "S1", time(21, 4, 15)))
    assert 'SELECT DISTINCT ON (CAST(ts_stop_times."Timestamp" - ts_stop_times.delay_in_seconds' in sql
    assert "BETWEEN '21:02:45' AND '21:05:45'" in sql


def test_nearest_reading_per_day_keeps_to_the_days_the_exact_time_runs_on():
    sql = _postgres_sql(nearest_reading_per_day("15", "S1", time(21, 4, 15)))
    assert "WITH exact_days AS" in sql
    assert "ts_stop_times.scheduled_time = '21:04:15'" in sql
    assert "EXTRACT(isodow FROM" in sql
    assert "exact_days.readings * 4 >=" in sql


def test_nearest_reading_per_day_wraps_the_tolerance_around_midnight():
    sql = _postgres_sql(nearest_reading_per_day("15", "S1", time(23, 59, 30)))
    assert "ts_stop_times.scheduled_time >= '23:58:00'" in sql
    assert "ts_stop_times.scheduled_time <= '00:01:00'" in sql


@pytest.mark.asyncio
async def test_aggregated_delay_for_a_stop_and_time_uses_the_nearest_readings():
    session = AsyncMock()
    result = MagicMock()
    result.one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result)
    repo = _repo(session)
    assert await repo.get_aggregated_delay_on_stop_on_route_on_time("15", "S1", time(21, 4, 15)) is None
    assert "DISTINCT ON" in _postgres_sql(session.execute.await_args.args[0])


@pytest.mark.asyncio
async def test_aggregated_delay_for_a_route_reads_every_row():
    session = AsyncMock()
    result = MagicMock()
    result.one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result)
    repo = _repo(session)
    await repo.get_aggregated_delay_on_stop_on_route_on_time("15")
    sql = _postgres_sql(session.execute.await_args.args[0])
    assert "DISTINCT ON" not in sql
    assert "ts_stop_times.route_code = '15'" in sql
