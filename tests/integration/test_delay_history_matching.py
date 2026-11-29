from collections.abc import AsyncIterator
from datetime import datetime, time, timedelta

import pytest
import pytest_asyncio
from SimplyTransport.lib import settings
from SimplyTransport.timescale.ts_stop_times.ts_stop_time_model import TSStopTimeModel
from SimplyTransport.timescale.ts_stop_times.ts_stop_time_repo import TSStopTimeRepo
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.asyncio(loop_scope="session")

STOP = "MATCHING_TEST_STOP"
ROUTE = "MATCH"


def _last(weekday: int, weeks_ago: int) -> datetime:
    """Midday on the given ISO weekday, ``weeks_ago`` weeks back."""
    today = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    days_back = (today.isoweekday() - weekday) % 7 + 7 * weeks_ago
    return today - timedelta(days=days_back)


def _reading(
    day: datetime, scheduled: time, delay: int, recorded_at: datetime | None = None
) -> TSStopTimeModel:
    return TSStopTimeModel(
        Timestamp=recorded_at or datetime.combine(day.date(), scheduled) + timedelta(seconds=delay + 150),
        stop_id=STOP,
        route_code=ROUTE,
        scheduled_time=scheduled,
        delay_in_seconds=delay,
    )


@pytest_asyncio.fixture(loop_scope="session")
async def repo(test_stack: None) -> AsyncIterator[TSStopTimeRepo]:
    engine = create_async_engine(settings.app.TIMESCALE_URL)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        await session.execute(delete(TSStopTimeModel).where(TSStopTimeModel.stop_id == STOP))
        await session.commit()
        yield TSStopTimeRepo(session=session)
        await session.execute(delete(TSStopTimeModel).where(TSStopTimeModel.stop_id == STOP))
        await session.commit()
    await engine.dispose()


async def _add(repo: TSStopTimeRepo, rows: list[TSStopTimeModel]) -> None:
    repo.session.add_all(rows)
    await repo.session.commit()


async def test_history_follows_a_timetable_shift_on_the_same_days(repo: TSStopTimeRepo) -> None:
    await _add(
        repo,
        [
            _reading(_last(7, 3), time(21, 5, 30), 60),
            _reading(_last(7, 2), time(21, 5, 30), 120),
            _reading(_last(7, 1), time(21, 4, 15), 180),
        ],
    )
    rows = await repo.get_delay_on_stop_on_route_on_time(ROUTE, STOP, time(21, 4, 15))
    assert sorted(row.delay_in_seconds for row in rows) == [60, 120, 180]


async def test_history_leaves_out_a_nearby_service_on_other_days(repo: TSStopTimeRepo) -> None:
    await _add(
        repo,
        [
            _reading(_last(7, 1), time(21, 4, 15), 30),
            _reading(_last(7, 2), time(21, 4, 15), 40),
            _reading(_last(3, 1), time(21, 5, 0), 900),
            _reading(_last(4, 1), time(21, 5, 0), 900),
        ],
    )
    rows = await repo.get_delay_on_stop_on_route_on_time(ROUTE, STOP, time(21, 4, 15))
    assert sorted(row.delay_in_seconds for row in rows) == [30, 40]


async def test_late_bus_recorded_after_midnight_stays_on_its_scheduled_day(repo: TSStopTimeRepo) -> None:
    saturday = _last(6, 1)
    sunday = saturday + timedelta(days=1)
    await _add(
        repo,
        [
            _reading(saturday, time(23, 30), 3000, recorded_at=datetime.combine(sunday.date(), time(0, 23))),
            _reading(sunday, time(23, 30), 60),
        ],
    )
    rows = await repo.get_delay_on_stop_on_route_on_time(ROUTE, STOP, time(23, 30))
    assert sorted(row.delay_in_seconds for row in rows) == [60, 3000]
