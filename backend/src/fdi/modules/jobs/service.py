"""API jobs (T5): the expensive routes, run off the request.

`/ask` and `/eval` (and two extraction routes since retired) each made many
sequential Azure calls inside one HTTP request -- minutes long, no timeout, and
dead the moment a proxy or browser gave up. Now the route validates what it
can answer instantly (is the client configured? does the document exist and
has it finished indexing? does the candidate exist?), writes an `api_job` row,
and publishes `fdi.run_job`. The worker calls `execute_job`, which walks the
row queued -> running -> succeeded | failed and stores the body the route used
to return inline.

Dispatch goes through the transactional outbox (S6, ADR-0010): the route
writes the job row and an `outbox_event` row in one transaction, and the
row is published after commit (`fdi.modules.jobs.outbox`), so no job is ever
stranded `queued` by a crash between the two. The worker's composition root
builds the services a job runs with from Settings (`fdi.workers.composition`)
and the tests build them from fakes.

Every job kind registers its handler (R3.2): each kind-owning module exposes
`register_job_handlers(registry)` and the composition root calls them at boot,
so this module -- the generic runner -- names no kind's module.

Delivery is at-least-once, so execution is guarded by a lease (migration
0021): a delivery claims the job only while it is queued, or running under
a stale heartbeat (its worker was lost). A duplicate of a job a live worker
holds is a no-op; a job whose worker died is re-published by the relay's
stale sweep and runs again.

`ask` jobs are not run here any more: `/ask` is an Agent run (S6), which
moves its job to `succeeded` itself. Its handler (`fdi.modules.agents.runtime.ask`) only
drains `ask` messages queued before that deploy.

Failure contract: a job that cannot be answered (an unconfigured client on the
worker, a document deleted after submit, an unknown candidate) FAILS with a
readable error -- never raises out of `execute_job`. An unexpected exception
also marks the job failed, then re-raises, so Celery and Sentry still see the
crash with its traceback; recording the failure is best-effort and never masks
the cause (workers/tasks.py rule 5).
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol, get_args

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.modules.jobs.leases import LeaseKeeper, renewal_interval
from fdi.modules.jobs.repository import JobLeaseRepository, JobRepository, LeaseLost

log = structlog.get_logger(__name__)

# The one spelling of the kind vocabulary on the Python side (the api_job
# CHECK constraint is the database's). The registered handlers are keyed by
# it and the jobs listing validates `?kind=` against it. `extract` and
# `factsheet` are retired (#62): old jobs keep them, nothing submits one.
JobKind = Literal["ask", "extract", "factsheet", "eval", "extraction", "research_report",
                  "llm_eval"]
JOB_KINDS: tuple[str, ...] = get_args(JobKind)
TERMINAL_STATUSES = frozenset({"succeeded", "failed"})


class JobRejected(Exception):
    """The job cannot be answered. Its message is what the caller reads: the
    route turns it into a 4xx before a job exists, the runner into the failed
    job's `error` after."""


class JobRuntime(Protocol):
    """What the runner itself reads from the services a job runs with. The
    services object is built by the composition root; each handler declares
    the slice of it that it reads."""

    @property
    def session_factory(self) -> "async_sessionmaker[AsyncSession]": ...

    # The job lease (see the module docstring): renewed every quarter of it.
    @property
    def lease_seconds(self) -> int: ...


@dataclass(frozen=True)
class JobRef:
    """Which job a handler is running: the id its spend is attributed to,
    and the correlation id its logs and usage rows carry."""

    job_id: str
    correlation_id: str
    # The job's lease keeper while the handler runs: a long handler (an
    # `llm_eval`) checks `lost` between steps and stops writing once it is, or
    # lets `check()`'s `LeaseLost` out, which ends the delivery quietly.
    lease: LeaseKeeper | None = None

    def check_lease(self) -> None:
        """Raise `LeaseLost` once another worker has the job."""
        if self.lease is not None:
            self.lease.check()


# A handler takes the params its route accepted, the job's services and its
# `JobRef`, and returns the body the route used to return inline
# (JSON-serialisable). `services` is whatever the composition root built; a
# handler types it with its own Protocol, so it is `Any` here.
JobHandler = Callable[[dict[str, object], Any, JobRef], Awaitable[object]]


class JobHandlerRegistry:
    """Job kind -> its handler. Each kind-owning module registers its own
    (`register_job_handlers(registry)`), at boot, from the composition root."""

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(self, kind: str, handler: JobHandler) -> None:
        if kind in self._handlers:
            raise ValueError(f"job kind {kind!r} already registered")
        self._handlers[kind] = handler

    def get(self, kind: str) -> JobHandler:
        """An unknown kind raises `KeyError(kind)` -- what the plain dict
        lookup raised before kinds registered (so a failed job reads
        `KeyError: '<kind>'`, as it always has)."""
        return self._handlers[kind]

    def kinds(self) -> tuple[str, ...]:
        return tuple(self._handlers)


# The process's registry: filled at boot by `fdi.workers.composition`.
JOB_HANDLERS = JobHandlerRegistry()


async def execute_job(
    job_id: str, services: JobRuntime, *, handlers: JobHandlerRegistry = JOB_HANDLERS
) -> None:
    """Run one job to a terminal status.

    At-least-once, like every task here (`task_acks_late`): a job already
    succeeded or failed is left alone; one a live worker holds is left to
    it; one a lost worker left `running` (stale lease) is run again in full
    -- re-spending its LLM calls is the price of never silently dropping a
    job."""
    token = str(uuid.uuid4())
    async with services.session_factory() as s:
        repo = JobRepository(s)
        job = await repo.get(job_id)
        if job is None:
            raise LookupError(f"job {job_id} not found")
        if job.status in TERMINAL_STATUSES:
            log.info("job.already_terminal", job_id=job_id, status=job.status)
            return
        kind, params, seen_status = job.kind, dict(job.params), job.status
        ref = JobRef(job_id=job_id, correlation_id=job.correlation_id)
        if not await JobLeaseRepository(s).claim(
            job_id, lease_token=token, stale_seconds=services.lease_seconds
        ):
            await s.rollback()
            log.info("job.held_elsewhere", job_id=job_id, status=seen_status)
            return
        await s.commit()

    async def renew() -> None:
        async with services.session_factory() as rs:
            await JobLeaseRepository(rs).renew(job_id, token)
            await rs.commit()

    log.info("job.running", job_id=job_id, kind=kind)
    try:
        async with LeaseKeeper(renew,
                               interval=renewal_interval(services.lease_seconds)) as keeper:
            result = await handlers.get(kind)(params, services,
                                              replace(ref, lease=keeper))
    except JobRejected as exc:
        await _record_failure(services, job_id, str(exc))
        return
    except LeaseLost:
        # The handler stopped because another worker has the job: its outcome
        # is that worker's to record.
        log.warning("job.lease_lost", job_id=job_id)
        return
    except Exception as exc:
        await _record_failure(services, job_id, f"{type(exc).__name__}: {exc}")
        raise

    try:
        async with services.session_factory() as s:
            # Still ours? A worker whose lease went stale (and whose job was
            # re-run elsewhere) must not overwrite the other run's outcome.
            await JobLeaseRepository(s).renew(job_id, token)
            await JobRepository(s).mark_succeeded(job_id, result)
            await s.commit()
    except LeaseLost:
        log.warning("job.lease_lost_at_finish", job_id=job_id)
        return
    except Exception as exc:
        # An unstorable result (not JSON-serialisable) or a DB blip here would
        # otherwise strand the row in `running` with the work already paid for.
        await _record_failure(
            services, job_id, f"result could not be stored: {type(exc).__name__}: {exc}"
        )
        raise
    log.info("job.succeeded", job_id=job_id, kind=kind)


async def _record_failure(services: JobRuntime, job_id: str, error: str) -> None:
    log.warning("job.failed", job_id=job_id, error=error)
    try:
        async with services.session_factory() as s:
            await JobRepository(s).mark_failed(job_id, error)
            await s.commit()
    except Exception as exc:  # noqa: BLE001 -- bookkeeping must not mask the cause
        log.error("job.mark_failed_failed", job_id=job_id, error=repr(exc))
