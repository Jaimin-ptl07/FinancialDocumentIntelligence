"""Per-Invitee rate limits, checked when work is submitted (productionization T7).

Two meters protect Azure spend in the Gated demo:

  - Daily quotas (Postgres, `fdi.modules.usage.DailyQuota`): one for
    submissions to the four expensive job routes -- which SHARE it, because
    what is being bounded is one person's Azure spend, not traffic to a URL --
    one for uploads, and one for retries of a Report's processing.
  - A cap on expensive jobs in flight (queued or running), counted from
    `api_job` itself, which is the record of what is actually running. A
    second counter could only ever disagree with it.

Order matters, and is part of the contract: a request refused for any reason
-- 404/409/503 at submit, the concurrency cap -- spends no quota. Only a job
that is admitted is charged, and if it then cannot be queued it is refunded.

What the caller sees:
  - every metered success carries `RateLimit-Limit`, `RateLimit-Remaining`
    and `RateLimit-Reset` (seconds until the window resets), the field names
    of the IETF httpapi RateLimit-header draft;
  - every refusal is a 429 problem+json whose `reason` is `daily_quota` or
    `concurrency`; a quota refusal adds `limit`, `remaining`, `reset_seconds`
    and a `Retry-After`, a concurrency refusal adds `limit` and
    `active_job_ids` -- what to wait for, since no clock can say when.
"""

import contextlib
from dataclasses import dataclass
from datetime import datetime

import structlog
from fastapi import HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.jobs.idempotency import REPLAYED_HEADER
from fdi.modules.jobs.repository import JobRepository
from fdi.modules.llmops.domain.gate import LLM_EVAL_JOB
from fdi.modules.usage import DailyQuota, QuotaState, SpendCap

log = structlog.get_logger(__name__)

JOBS = "jobs"
# Job kinds the in-flight cap does not count (see `admit_job`).
UNMETERED_JOB_KINDS = (LLM_EVAL_JOB,)
UPLOADS = "uploads"
RETRIES = "retries"

# Headers a cross-origin browser may read: CORSMiddleware's expose_headers.
# `X-Audit-Truncated` tells the Audit log's CSV export (#89) it was cut short.
EXPOSED_HEADERS = ["RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset", "Retry-After",
                   "X-Audit-Truncated", REPLAYED_HEADER]


@dataclass(frozen=True)
class RateLimits:
    quota: DailyQuota
    jobs_per_day: int
    uploads_per_day: int
    max_concurrent_jobs: int
    stale_job_seconds: int
    # S10: the per-Invitee daily spend cap on Agent runs and Extraction runs
    # (fdi.modules.usage.service). None: no cap.
    spend: SpendCap | None = None
    retries_per_day: int = 20


def _quota_headers(state: QuotaState) -> dict[str, str]:
    return {
        "RateLimit-Limit": str(state.limit),
        "RateLimit-Remaining": str(state.remaining),
        "RateLimit-Reset": str(state.reset_seconds),
    }


def set_quota_headers(response: Response, state: QuotaState) -> None:
    """Put the caller's remaining quota on a metered success."""
    response.headers.update(_quota_headers(state))


def _quota_exceeded(what: str, state: QuotaState) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail={
            "message": (
                f"Daily limit reached: {state.limit} {what} per day. "
                f"It resets in {state.reset_seconds} seconds."
            ),
            "reason": "daily_quota",
            "limit": state.limit,
            "remaining": state.remaining,
            "reset_seconds": state.reset_seconds,
        },
        headers={**_quota_headers(state), "Retry-After": str(state.reset_seconds)},
    )


async def admit_job(session: AsyncSession, limits: RateLimits, user_id: str) -> QuotaState:
    """Admit one expensive job for `user_id`, or raise the 429.

    Takes the user's submission lock in `session`'s transaction, so the
    caller must create the job row and commit in that SAME transaction: the
    commit is what releases the lock, after the new row is visible to the
    next submission's count.

    `llm_eval` jobs (a registry eval and its child runs' jobs) are not
    counted: they are not the admin's submissions -- one eval at a time is
    `start_eval`'s rule, and its spend is the admin's daily cap -- so an
    admin's own `/ask` is not refused while an eval runs."""
    repo = JobRepository(session)
    await repo.lock_submissions(user_id)
    active = await repo.in_flight_ids(user_id, stale_after_seconds=limits.stale_job_seconds,
                                      exclude_kinds=UNMETERED_JOB_KINDS)
    if len(active) >= limits.max_concurrent_jobs:
        await session.rollback()
        raise HTTPException(
            status_code=429,
            detail={
                "message": (
                    f"You already have {len(active)} job(s) in progress; at most "
                    f"{limits.max_concurrent_jobs} may run at once. Wait for it to "
                    "finish, then submit again."
                ),
                "reason": "concurrency",
                "limit": limits.max_concurrent_jobs,
                "active_job_ids": active,
            },
        )
    state = await limits.quota.consume(JOBS, user_id, limits.jobs_per_day)
    if not state.allowed:
        await session.rollback()
        raise _quota_exceeded("expensive jobs", state)
    return state


async def admit_upload(limits: RateLimits, user_id: str) -> QuotaState:
    state = await limits.quota.consume(UPLOADS, user_id, limits.uploads_per_day)
    if not state.allowed:
        raise _quota_exceeded("uploads", state)
    return state


async def admit_retry(limits: RateLimits, user_id: str) -> QuotaState:
    """One Retry of a Report's processing (E2 spec §13.3)."""
    state = await limits.quota.consume(RETRIES, user_id, limits.retries_per_day)
    if not state.allowed:
        raise _quota_exceeded("retries", state)
    return state


async def refund(
    limits: RateLimits, bucket: str, user_id: str, *, window_start: datetime
) -> None:
    """Return a unit for admitted work that never happened, to the window it was
    spent in. Best-effort: it runs while another exception is propagating, and
    must not replace it."""
    try:
        await limits.quota.refund(bucket, user_id, window_start=window_start)
    except Exception as exc:  # noqa: BLE001
        with contextlib.suppress(Exception):
            log.warning("ratelimit.refund_failed", bucket=bucket, user_id=user_id, error=repr(exc))
