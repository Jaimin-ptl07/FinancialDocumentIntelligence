"""The daily quota's counter on real Postgres (`DailyQuota`, ticket #230):
limits hold under concurrency, a refund goes back to the window it was spent
in, and old windows are purged. What an Invitee sees over HTTP is
test_rate_limits.py."""

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.usage import DailyQuota

pytestmark = pytest.mark.integration

DAY = 86_400


@pytest.fixture
def session_factory(migrated_engine):
    return make_session_factory(migrated_engine)


@pytest.fixture
def user() -> str:
    return str(uuid.uuid4())


async def _count(session_factory, user: str, window_start: datetime) -> int | None:
    async with session_factory() as s:
        return await s.scalar(
            text("SELECT count FROM daily_quota WHERE bucket = 'jobs' "
                 "AND user_id = :user AND window_start = :start"),
            {"user": user, "start": window_start},
        )


async def test_fifty_requests_at_a_limit_of_twenty_admit_exactly_twenty(
    session_factory, user
) -> None:
    """Including the window's first requests, which race to insert the row."""
    quota = DailyQuota(session_factory, window_seconds=DAY)

    states = await asyncio.gather(*(quota.consume("jobs", user, 20) for _ in range(50)))

    admitted = [state for state in states if state.allowed]
    assert len(admitted) == 20
    assert sorted(state.remaining for state in admitted) == list(range(20))
    assert {state.remaining for state in states if not state.allowed} == {0}
    assert await _count(session_factory, user, states[0].window_start) == 20


async def test_a_limit_of_zero_admits_none(session_factory, user) -> None:
    quota = DailyQuota(session_factory, window_seconds=DAY)

    state = await quota.consume("jobs", user, 0)

    assert (state.allowed, state.limit, state.remaining) == (False, 0, 0)
    assert await _count(session_factory, user, state.window_start) is None


async def test_the_window_is_the_utc_day_and_the_reset_is_its_end(
    session_factory, user
) -> None:
    quota = DailyQuota(session_factory, window_seconds=DAY)

    state = await quota.consume("jobs", user, 5)

    assert (state.window_start.hour, state.window_start.minute) == (0, 0)
    assert 1 <= state.reset_seconds <= DAY


async def test_a_refund_gives_one_unit_back_and_never_goes_below_zero(
    session_factory, user
) -> None:
    quota = DailyQuota(session_factory, window_seconds=DAY)
    spent = await quota.consume("jobs", user, 1)

    await quota.refund("jobs", user, window_start=spent.window_start)
    await quota.refund("jobs", user, window_start=spent.window_start)

    assert await _count(session_factory, user, spent.window_start) == 0
    again = await quota.consume("jobs", user, 1)
    assert again.allowed
    assert not (await quota.consume("jobs", user, 1)).allowed


async def test_a_refund_without_a_window_goes_to_the_current_one(
    session_factory, user
) -> None:
    quota = DailyQuota(session_factory, window_seconds=DAY)
    spent = await quota.consume("jobs", user, 5)

    await quota.refund("jobs", user)

    assert await _count(session_factory, user, spent.window_start) == 0


async def test_a_refund_after_the_window_rolled_over_stays_in_its_own_window(
    session_factory, user
) -> None:
    quota = DailyQuota(session_factory, window_seconds=1)
    first = await quota.consume("jobs", user, 5)
    await asyncio.sleep(1.1)
    second = await quota.consume("jobs", user, 5)
    assert second.window_start > first.window_start

    await quota.refund("jobs", user, window_start=first.window_start)
    await quota.refund("jobs", user, window_start=first.window_start)

    assert await _count(session_factory, user, first.window_start) == 0
    assert await _count(session_factory, user, second.window_start) == 1


async def test_the_purge_deletes_only_windows_older_than_seven_days(
    session_factory, user
) -> None:
    quota = DailyQuota(session_factory, window_seconds=DAY)
    today = (await quota.consume("jobs", user, 5)).window_start
    recent, old = today - timedelta(days=6), today - timedelta(days=8)
    async with session_factory.begin() as s:
        for start in (recent, old):
            await s.execute(
                text("INSERT INTO daily_quota (bucket, user_id, window_start, count) "
                     "VALUES ('jobs', :user, :start, 1)"),
                {"user": user, "start": start},
            )

    await quota.purge()

    assert await _count(session_factory, user, old) is None
    assert await _count(session_factory, user, recent) == 1
    assert await _count(session_factory, user, today) == 1


async def test_the_purge_keeps_a_window_longer_than_the_retention(
    session_factory, user
) -> None:
    # One window since 2001, so its row is far older than the retention.
    quota = DailyQuota(session_factory, window_seconds=1_000_000_000)
    spent = await quota.consume("jobs", user, 5)

    await quota.purge()

    assert await _count(session_factory, user, spent.window_start) == 1
