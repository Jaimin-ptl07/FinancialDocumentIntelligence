"""A refund names the window its unit was spent in (fdi.modules.jobs.limits),
so one made after the window rolled over cannot credit the next one."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from fdi.modules.jobs.limits import RateLimits, admit_retry, refund
from fdi.modules.usage import QuotaState


def _limits(quota: AsyncMock) -> RateLimits:
    return RateLimits(
        quota=quota, jobs_per_day=1, uploads_per_day=1,
        max_concurrent_jobs=1, stale_job_seconds=1,
    )


async def test_the_refund_goes_to_the_window_the_unit_was_spent_in() -> None:
    quota = AsyncMock()
    spent_in = datetime(2026, 11, 29, tzinfo=UTC)

    await refund(_limits(quota), "jobs", "u1", window_start=spent_in)

    quota.refund.assert_awaited_once_with("jobs", "u1", window_start=spent_in)


async def test_a_failing_refund_does_not_replace_the_error_being_raised() -> None:
    quota = AsyncMock()
    quota.refund.side_effect = ConnectionError("down")

    await refund(_limits(quota), "jobs", "u1", window_start=datetime(2026, 11, 29, tzinfo=UTC))


async def test_a_person_has_twenty_retries_a_day_counted_apart() -> None:
    quota = AsyncMock()
    quota.consume.return_value = QuotaState(
        allowed=False, limit=20, remaining=0, reset_seconds=60,
        window_start=datetime(2027, 1, 1, tzinfo=UTC))

    with pytest.raises(HTTPException) as refused:
        await admit_retry(_limits(quota), "u1")

    assert refused.value.status_code == 429
    quota.consume.assert_awaited_once_with("retries", "u1", 20)
