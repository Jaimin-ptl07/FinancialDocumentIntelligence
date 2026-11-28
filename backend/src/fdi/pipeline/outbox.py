"""The transactional outbox (S6, ADR-0010): no request stranded between
commit and publish.

Every queued request -- an Agent run, an API job -- is written to Postgres
together with an `outbox_event` row in ONE transaction. Publishing to the
broker happens after commit, from the outbox:

* the API's fast path publishes the rows it just committed, so a healthy
  system dispatches as quickly as before;
* the relay (`fdi-agent relay`) publishes anything still unsent -- a
  crash between commit and publish, a broker outage -- and sweeps runs and
  jobs whose worker was lost (stale lease) back onto the outbox.

Publishing is at-least-once: a row is marked sent only after the broker took
it, so a crash in between publishes it twice. Consumers are idempotent --
a run or job delivery claims a lease keyed by its id (and, for a run, its
dispatch version); a duplicate loses the claim and exits.

Rows are locked FOR UPDATE SKIP LOCKED while being published, so the fast
path and any number of relays never publish the same row concurrently.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.core.agent_runtime import EventType, RunStatus, event
from fdi.platform.db.agent_repository import (
    AgentRunRepository,
    JobLeaseRepository,
    OutboxRepository,
)
from fdi.platform.db.repository import JobRepository

log = structlog.get_logger(__name__)

TOPIC_AGENT_RUN: Final = "agent_run"
TOPIC_API_JOB: Final = "api_job"

# A failed publish is retried after this long, doubling per attempt, capped.
_RETRY_BASE_SECONDS: Final = 2
_RETRY_MAX_SECONDS: Final = 300


class MessageSender(Protocol):
    """The slice of a Celery task the outbox needs (see fdi.pipeline.dispatch)."""

    def apply_async(self, args: list[object], kwargs: dict[str, object]) -> object: ...


@dataclass(frozen=True)
class OutboxPublisher:
    """Topic -> the task that consumes it. Built at the composition root
    (the API lifespan, the relay CLI); `pipeline` never names a task."""

    agent_run: MessageSender
    api_job: MessageSender

    def publish(self, topic: str, payload: Mapping[str, object]) -> None:
        correlation_id = str(payload.get("correlation_id") or "")
        if topic == TOPIC_AGENT_RUN:
            self.agent_run.apply_async(
                args=[str(payload["run_id"]), int(str(payload["dispatch_version"]))],
                kwargs={"correlation_id": correlation_id},
            )
        elif topic == TOPIC_API_JOB:
            self.api_job.apply_async(
                args=[str(payload["job_id"])], kwargs={"correlation_id": correlation_id},
            )
        else:
            raise ValueError(f"unknown outbox topic {topic!r}")


def agent_run_message(run_id: str, dispatch_version: int, correlation_id: str) -> dict[str, object]:
    return {"run_id": run_id, "dispatch_version": dispatch_version,
            "correlation_id": correlation_id}


def api_job_message(job_id: str, correlation_id: str) -> dict[str, object]:
    return {"job_id": job_id, "correlation_id": correlation_id}


async def publish_pending(
    session_factory: "async_sessionmaker[AsyncSession]",
    publisher: OutboxPublisher,
    *,
    ids: Sequence[str] | None = None,
    limit: int = 100,
) -> int:
    """Publish unsent rows (only `ids`, when given) and mark each sent.

    One transaction per batch, rows locked: a row is marked sent in the same
    transaction that published it, so it is published again only if this
    process dies between the broker accepting it and the commit -- the
    at-least-once window, covered by consumer idempotency. A row whose publish
    fails is backed off and left for the relay; the error never propagates,
    because the request it belongs to is already durable."""
    published = 0
    async with session_factory() as s:
        repo = OutboxRepository(s)
        for row in await repo.lock_unsent(limit=limit, ids=ids):
            try:
                publisher.publish(row.topic, row.payload)
            except Exception as exc:  # noqa: BLE001 -- the relay retries it
                delay = min(_RETRY_BASE_SECONDS * 2 ** row.attempts, _RETRY_MAX_SECONDS)
                log.warning("outbox.publish_failed", outbox_id=row.id, topic=row.topic,
                            attempts=row.attempts + 1, retry_in_s=delay, error=repr(exc))
                await repo.mark_failed(row.id, repr(exc), retry_in_seconds=delay)
                continue
            await repo.mark_published(row.id)
            published += 1
        await s.commit()
    return published


async def sweep_stale(
    session_factory: "async_sessionmaker[AsyncSession]", *, lease_seconds: int
) -> int:
    """Put work whose worker was lost back on the outbox.

    A run `running` under a stale lease is re-dispatched at its CURRENT
    dispatch version (its claim then succeeds because the lease is stale,
    and it resumes from its checkpoint) -- unless its cancel was requested,
    in which case it is cancelled here, since no worker will. An API job
    under a stale lease is re-published. Nothing is re-owed twice: a target
    that already has an unsent message is skipped."""
    swept = 0
    async with session_factory() as s:
        runs = AgentRunRepository(s)
        outbox = OutboxRepository(s)
        for run in await runs.stale_running(stale_seconds=lease_seconds):
            if run.cancel_requested_at is not None:
                if await runs.cancel_abandoned(run.id):
                    await runs.append_event(run.id, event(EventType.RUN_CANCELLED))
                    await runs.withdraw_pending_approvals(run.id)
                    if run.api_job_id:
                        await JobRepository(s).mark_failed(run.api_job_id,
                                                           "cancelled by the Invitee")
                log.info("outbox.sweep_cancelled", run_id=run.id)
                swept += 1
                continue
            if await outbox.has_unsent(TOPIC_AGENT_RUN, "run_id", run.id):
                continue
            await outbox.add(TOPIC_AGENT_RUN, agent_run_message(
                run.id, run.dispatch_version, run.correlation_id))
            log.warning("outbox.sweep_run", run_id=run.id, status=RunStatus.RUNNING.value)
            swept += 1
        for job in await JobLeaseRepository(s).stale_running(stale_seconds=lease_seconds):
            if await outbox.has_unsent(TOPIC_API_JOB, "job_id", job.id):
                continue
            await outbox.add(TOPIC_API_JOB, api_job_message(job.id, job.correlation_id))
            log.warning("outbox.sweep_job", job_id=job.id, kind=job.kind)
            swept += 1
        await s.commit()
    return swept


class OutboxDispatcher:
    """How the API queues work (ADR-0010): `enqueue_*` writes the outbox row
    inside the caller's transaction; after the caller commits, `flush`
    publishes those rows at once (the fast path). Whatever `flush` cannot
    publish, the relay will -- so `flush` never raises: the request is
    already durable, and a broker outage must not turn it into a 500."""

    def __init__(
        self, session_factory: "async_sessionmaker[AsyncSession]", publisher: OutboxPublisher
    ) -> None:
        self._session_factory = session_factory
        self._publisher = publisher

    @staticmethod
    async def enqueue_job(session: AsyncSession, job_id: str, correlation_id: str) -> str:
        return await OutboxRepository(session).add(
            TOPIC_API_JOB, api_job_message(job_id, correlation_id))

    async def flush(self, outbox_ids: Sequence[str]) -> None:
        if not outbox_ids:
            return
        try:
            await publish_pending(self._session_factory, self._publisher, ids=outbox_ids)
        except Exception as exc:  # noqa: BLE001 -- the relay publishes it
            log.warning("outbox.fast_path_failed", outbox_ids=list(outbox_ids), error=repr(exc))
