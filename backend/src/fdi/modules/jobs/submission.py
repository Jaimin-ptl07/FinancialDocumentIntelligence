"""Admitting, persisting and publishing an API job (T5, T7, S6).

Shared by every route that queues expensive work -- the unversioned routes
(`/ask`, `/eval`) and the `/api/v1/` resources
(Extraction runs) -- so there is exactly one admission path: one rate limit,
one refund rule, one place the job row becomes visible before its message is
published.

Publishing goes through the transactional outbox (ADR-0010): the job row and
its outbox row commit together, then the outbox row is published. A crash or
broker outage after the commit can delay a job (the relay publishes it), but
never strand it `queued` forever.
"""

import uuid
from collections.abc import Awaitable, Callable

import structlog
from fastapi import Response, status
from sqlalchemy.ext.asyncio import AsyncSession

import fdi.modules.jobs.limits as ratelimit
from fdi.modules.jobs.idempotency import Idempotency
from fdi.modules.jobs.outbox import OutboxDispatcher
from fdi.modules.jobs.repository import JobRepository
from fdi.modules.jobs.schemas import JobAccepted
from fdi.modules.usage import admit_spend

log = structlog.get_logger(__name__)

# Job kinds whose model spend counts against the Invitee's daily cap and that
# are not Agent runs (an Agent run is admitted by AgentRunService.submit,
# which also turns what is left of the cap into the run's allowance).
SPEND_CAPPED_JOBS = frozenset({"extraction"})


async def submit_job(
    session: AsyncSession,
    dispatcher: OutboxDispatcher,
    limits: ratelimit.RateLimits,
    response: Response,
    *,
    user_id: str,
    kind: str,
    params: dict[str, object],
    correlation_id: str,
    before_commit: Callable[[str], Awaitable[None]] | None = None,
    enqueue: Callable[[str], Awaitable[str]] | None = None,
    idempotency: Idempotency | None = None,
    answer: Callable[[JobAccepted], object] | None = None,
) -> JobAccepted:
    """Admit (T7), persist with its outbox row, THEN publish: a worker that
    wins the race must find the row. The submitting request's correlation id
    becomes the job's, so the 202 the caller holds names every log line the
    worker writes.

    Admission holds the caller's submission lock until the commit below, so
    the row is visible before the next submission counts jobs in flight.

    `before_commit(job_id)` runs inside the same transaction, after the job
    row exists -- so a row that points at the job (an Extraction run) commits
    atomically with it, and the worker can never see one without the other.

    `enqueue(job_id)` replaces the job's own outbox row with another's (it
    returns that row's id): `/ask` queues an Agent run, not the job.

    `idempotency`: the route has called its `replay` already; the answer is recorded here, with
    the job. `answer(accepted)` is what the route answers, if that is not the JobAccepted."""
    if kind in SPEND_CAPPED_JOBS:
        # S10: spend-capped work an Agent run does not admit for itself.
        # Before the quota, so a refusal spends none.
        await admit_spend(session, user_id, limits.spend)
    quota = await ratelimit.admit_job(session, limits, user_id)
    job_id = str(uuid.uuid4())
    try:
        await JobRepository(session).create(
            job_id=job_id, user_id=user_id, kind=kind, params=params,
            correlation_id=correlation_id,
        )
        if before_commit is not None:
            await before_commit(job_id)
        if enqueue is not None:
            outbox_id = await enqueue(job_id)
        else:
            outbox_id = await dispatcher.enqueue_job(session, job_id, correlation_id)
        accepted = JobAccepted(job_id=job_id, correlation_id=correlation_id, status="queued")
        if idempotency is not None:
            await idempotency.record(
                session, status_code=status.HTTP_202_ACCEPTED,
                body=accepted if answer is None else answer(accepted))
        await session.commit()
    except Exception:
        # Nothing committed, so nothing will be spent: charge nothing.
        await ratelimit.refund(
            limits, ratelimit.JOBS, user_id, window_start=quota.window_start
        )
        raise
    await dispatcher.flush([outbox_id])
    log.info("job.queued", job_id=job_id, kind=kind)
    ratelimit.set_quota_headers(response, quota)
    return accepted
