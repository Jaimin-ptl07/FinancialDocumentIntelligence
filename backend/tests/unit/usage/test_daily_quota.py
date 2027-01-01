"""The daily quota's pure parts (fdi.modules.usage): where a window starts and
ends. Counting itself is Postgres's job:
tests/integration/jobs/test_daily_quota.py."""

from datetime import UTC, datetime

from fdi.modules.usage.repository import quota_window


def test_a_daily_window_is_the_utc_day() -> None:
    moment = datetime(2026, 11, 29, 18, 30, 5, tzinfo=UTC)
    assert quota_window(moment, 86_400) == (
        datetime(2026, 11, 29, tzinfo=UTC),
        datetime(2026, 11, 30, tzinfo=UTC),
    )


def test_midnight_opens_the_next_window() -> None:
    start, _ = quota_window(datetime(2026, 11, 30, tzinfo=UTC), 86_400)
    assert start == datetime(2026, 11, 30, tzinfo=UTC)


def test_short_windows_are_aligned_to_the_epoch() -> None:
    start, end = quota_window(datetime(2026, 11, 29, 0, 0, 3, 500_000, tzinfo=UTC), 2)
    assert (start.second, end.second) == (2, 4)
