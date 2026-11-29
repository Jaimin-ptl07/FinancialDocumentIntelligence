"""Persistence for Agent runs and the outbox (S6, migration 0021).

Every state change a worker makes to a run is CONDITIONAL on the lease it
holds (`lease_token`): a worker that lost its lease -- because its heartbeat
went stale and the run was resumed elsewhere -- finds its writes match no row
and stops (`LeaseLost`). That, plus the claim on (run id, dispatch version),
is what makes at-least-once delivery safe: a duplicate message can never run
a run twice at once, and a superseded worker can never write over the
current one.

Clock: every comparison uses the database's `now()`, never the worker's, so
two hosts with skewed clocks still agree on whose lease is stale.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import ColumnElement, and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from fdi.core.agent_runtime import (
    TERMINAL_RUN_STATUSES,
    ApprovalStatus,
    RunEvent,
    RunStatus,
    TaskStatus,
)
from fdi.platform.db.models import (
    AgentApprovalRow,
    AgentEventRow,
    AgentRunRow,
    AgentTaskRow,
    AgentToolInvocationRow,
    ApiJob,
    AppUser,
    OutboxEventRow,
)

# The Postgres NOTIFY channel a Run event is announced on (payload: run id).
# The SSE endpoint's listener wakes on it; the event itself is read from the
# table, so a missed notification costs latency, never an event.
EVENT_CHANNEL: Final = "fdi_agent_event"

_TERMINAL = tuple(s.value for s in TERMINAL_RUN_STATUSES)


class LeaseLost(Exception):
    """This worker no longer holds the run's (or job's) lease: another
    delivery resumed it, or it was cancelled/finished elsewhere. Stop
    without writing anything else."""


def _stale(column: InstrumentedAttribute[datetime | None], seconds: int) -> ColumnElement[bool]:
    """The lease's heartbeat is absent or older than `seconds` (database clock)."""
    return or_(
        column.is_(None),
        column < func.now() - func.make_interval(0, 0, 0, 0, 0, 0, seconds),
    )


@dataclass(frozen=True)
class Claim:
    """The outcome of a worker's claim on a run.

    `claimed` -- this worker holds the lease now; `resumed` says the run had
    been started before (a checkpoint may exist). Otherwise `reason` says why
    the delivery is a no-op: the run is gone, finished, waiting on a person,
    superseded by a newer dispatch, or held by a live worker."""

    claimed: bool
    reason: str
    resumed: bool = False
    run: AgentRunRow | None = None


@dataclass(frozen=True)
class Progress:
    """What the runtime reads back each time it renews its lease."""

    cancel_requested: bool
    steps: int
    dispatches: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    started_at: datetime | None


class AgentRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    # ---------------------------------------------------------------- create

    async def create(
        self,
        *,
        run_id: str,
        user_id: str,
        graph: str,
        request: str,
        params: Mapping[str, object],
        budget: Mapping[str, object],
        correlation_id: str,
        company_id: str | None = None,
        conversation_id: str | None = None,
        api_job_id: str | None = None,
        intent: str | None = None,
        research_session_id: str | None = None,
        trace_parent: str | None = None,
    ) -> AgentRunRow:
        row = AgentRunRow(
            id=run_id, user_id=user_id, graph=graph, request=request, params=dict(params),
            budget=dict(budget), status=RunStatus.QUEUED.value, correlation_id=correlation_id,
            company_id=company_id, conversation_id=conversation_id, api_job_id=api_job_id,
            research_session_id=research_session_id, intent=intent, dispatch_version=1,
            trace_parent=trace_parent,
            last_event_seq=0, steps=0, dispatches=0, tool_calls=0, input_tokens=0,
            output_tokens=0,
        )
        self._s.add(row)
        await self._s.flush()
        return row

    async def runs_for_research_session(self, session_id: str) -> list[AgentRunRow]:
        rows = await self._s.scalars(
            select(AgentRunRow).where(AgentRunRow.research_session_id == session_id)
            .order_by(AgentRunRow.created_at, AgentRunRow.id))
        return list(rows)

    async def create_task(
        self, *, run_id: str, specialist: str, description: str,
        dependencies: Sequence[str] = (), task_id: str | None = None,
    ) -> AgentTaskRow:
        row = AgentTaskRow(
            id=task_id or str(uuid.uuid4()), run_id=run_id, specialist=specialist,
            description=description, status=TaskStatus.PENDING.value,
            dependencies=list(dependencies), tool_calls=0, attempts=0,
        )
        self._s.add(row)
        await self._s.flush()
        return row

    # ---------------------------------------------------------------- events

    async def append_event(self, run_id: str, ev: RunEvent) -> int:
        """Append one Run event with the run's next sequence number and
        announce it. The counter is bumped on the run row, whose row lock
        serialises concurrent appends, so `seq` is gap-free per run. NOTIFY is
        transactional: listeners hear it only if this transaction commits."""
        seq = (await self._s.execute(
            update(AgentRunRow).where(AgentRunRow.id == run_id)
            .values(last_event_seq=AgentRunRow.last_event_seq + 1)
            .returning(AgentRunRow.last_event_seq)
        )).scalar_one()
        self._s.add(AgentEventRow(
            run_id=run_id, seq=seq, type=ev.type.value, payload=dict(ev.payload),
        ))
        await self._s.flush()
        await self._s.execute(
            text("SELECT pg_notify(:channel, :run_id)"),
            {"channel": EVENT_CHANNEL, "run_id": run_id},
        )
        return int(seq)

    async def events(
        self, run_id: str, *, after_seq: int = 0, limit: int = 500,
        exclude_types: Sequence[str] = (),
    ) -> list[AgentEventRow]:
        stmt = select(AgentEventRow).where(AgentEventRow.run_id == run_id,
                                           AgentEventRow.seq > after_seq)
        if exclude_types:
            stmt = stmt.where(AgentEventRow.type.not_in(list(exclude_types)))
        rows = await self._s.scalars(stmt.order_by(AgentEventRow.seq).limit(limit))
        return list(rows)

    # ---------------------------------------------------------------- reads

    async def get(self, run_id: str) -> AgentRunRow | None:
        row: AgentRunRow | None = await self._s.get(AgentRunRow, run_id, populate_existing=True)
        return row

    async def get_for_user(self, run_id: str, user_id: str) -> AgentRunRow | None:
        row: AgentRunRow | None = await self._s.scalar(
            select(AgentRunRow).where(AgentRunRow.id == run_id, AgentRunRow.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        return row

    async def get_by_job(self, api_job_id: str) -> AgentRunRow | None:
        row: AgentRunRow | None = await self._s.scalar(
            select(AgentRunRow).where(AgentRunRow.api_job_id == api_job_id)
        )
        return row

    async def list_for_user(
        self, user_id: str, *, status: str | None = None, company_id: str | None = None,
        limit: int = 50,
    ) -> list[AgentRunRow]:
        stmt = select(AgentRunRow).where(AgentRunRow.user_id == user_id)
        if status is not None:
            stmt = stmt.where(AgentRunRow.status == status)
        if company_id is not None:
            stmt = stmt.where(AgentRunRow.company_id == company_id)
        rows = await self._s.scalars(
            stmt.order_by(AgentRunRow.created_at.desc(), AgentRunRow.id).limit(limit)
        )
        return list(rows)

    async def tasks(self, run_id: str) -> list[AgentTaskRow]:
        rows = await self._s.scalars(
            select(AgentTaskRow).where(AgentTaskRow.run_id == run_id)
            .order_by(AgentTaskRow.created_at, AgentTaskRow.id)
        )
        return list(rows)

    # ---------------------------------------------------------------- claim

    async def claim(
        self, run_id: str, dispatch_version: int, *, lease_token: str, stale_seconds: int
    ) -> Claim:
        """Take the run's lease for this delivery, or say why not.

        Claimable: the dispatch version matches AND the run is queued, or
        running under a lease whose heartbeat is stale (its worker was lost).
        A fresh lease means a live worker has it -- this delivery is a
        duplicate, and the relay's stale sweep re-dispatches the run should
        that worker die."""
        row = (await self._s.execute(
            update(AgentRunRow)
            .where(
                AgentRunRow.id == run_id,
                AgentRunRow.dispatch_version == dispatch_version,
                AgentRunRow.cancel_requested_at.is_(None),
                or_(
                    AgentRunRow.status == RunStatus.QUEUED.value,
                    and_(AgentRunRow.status == RunStatus.RUNNING.value,
                         _stale(AgentRunRow.heartbeat_at, stale_seconds)),
                ),
            )
            .values(
                status=RunStatus.RUNNING.value, lease_token=lease_token,
                heartbeat_at=func.now(),
                started_at=func.coalesce(AgentRunRow.started_at, func.now()),
            )
            .returning(AgentRunRow.id, AgentRunRow.steps)
        )).first()
        if row is not None:
            run = await self.get(run_id)
            # A run that has taken a step before has a checkpoint to resume.
            return Claim(claimed=True, reason="claimed", resumed=bool(row.steps), run=run)
        run = await self.get(run_id)
        if run is None:
            return Claim(claimed=False, reason="not_found")
        if run.status in _TERMINAL:
            return Claim(claimed=False, reason="finished", run=run)
        if run.dispatch_version != dispatch_version:
            return Claim(claimed=False, reason="superseded", run=run)
        if run.cancel_requested_at is not None:
            return Claim(claimed=False, reason="cancel_requested", run=run)
        if run.status == RunStatus.AWAITING_APPROVAL.value:
            return Claim(claimed=False, reason="awaiting_approval", run=run)
        return Claim(claimed=False, reason="held", run=run)

    async def renew(self, run_id: str, lease_token: str, **delta: int) -> Progress:
        """Renew the lease and add usage counters in one statement; raise
        `LeaseLost` if this worker no longer holds the run."""
        values: dict[str, object] = {"heartbeat_at": func.now()}
        for key, amount in delta.items():
            if amount:
                column = getattr(AgentRunRow, key)
                values[key] = column + amount
        row = (await self._s.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run_id, AgentRunRow.lease_token == lease_token,
                   AgentRunRow.status == RunStatus.RUNNING.value)
            .values(**values)
            .returning(
                AgentRunRow.cancel_requested_at, AgentRunRow.steps, AgentRunRow.dispatches,
                AgentRunRow.tool_calls, AgentRunRow.input_tokens, AgentRunRow.output_tokens,
                AgentRunRow.started_at,
            )
        )).first()
        if row is None:
            raise LeaseLost(run_id)
        return Progress(
            cancel_requested=row.cancel_requested_at is not None, steps=row.steps,
            dispatches=row.dispatches, tool_calls=row.tool_calls,
            input_tokens=row.input_tokens, output_tokens=row.output_tokens,
            started_at=row.started_at,
        )

    async def finish(
        self, run_id: str, lease_token: str, *, status: RunStatus,
        result: object = None, error: str | None = None, stop_reason: str | None = None,
        versions: Mapping[str, object] | None = None,
    ) -> None:
        """Move a run this worker holds to a terminal status (or to
        `awaiting_approval`) and release its lease."""
        terminal = status in TERMINAL_RUN_STATUSES
        res = await self._s.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run_id, AgentRunRow.lease_token == lease_token,
                   AgentRunRow.status == RunStatus.RUNNING.value)
            .values(
                status=status.value, result=result, error=error, stop_reason=stop_reason,
                lease_token=None, heartbeat_at=None,
                **({"versions": dict(versions)} if versions is not None else {}),
                finished_at=func.now() if terminal else None,
            )
        )
        if res.rowcount != 1:  # type: ignore[attr-defined]
            raise LeaseLost(run_id)

    async def release(self, run_id: str, lease_token: str) -> None:
        """Give the lease back without changing status (a run whose worker is
        shutting down mid-run): the next delivery claims it at once instead
        of waiting for the heartbeat to go stale."""
        await self._s.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run_id, AgentRunRow.lease_token == lease_token)
            .values(heartbeat_at=None, lease_token=None)
        )

    # ---------------------------------------------------------------- control

    async def request_cancel(self, run_id: str) -> AgentRunRow | None:
        """Flag the run cancelled. A run no worker holds (queued, awaiting an
        Approval, or failed) is cancelled at once; a running one is cancelled
        by its worker at its next step. Returns the row, or None if it is
        already finished."""
        row = (await self._s.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run_id, AgentRunRow.status.notin_(_TERMINAL))
            .values(cancel_requested_at=func.coalesce(AgentRunRow.cancel_requested_at,
                                                      func.now()))
            .returning(AgentRunRow.id)
        )).first()
        if row is None:
            return None
        await self._s.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run_id,
                   or_(AgentRunRow.status.in_((RunStatus.QUEUED.value,
                                               RunStatus.AWAITING_APPROVAL.value)),
                       and_(AgentRunRow.status == RunStatus.RUNNING.value,
                            AgentRunRow.lease_token.is_(None))))
            .values(status=RunStatus.CANCELLED.value, finished_at=func.now())
        )
        return await self.get(run_id)

    async def cancel_abandoned(self, run_id: str) -> bool:
        """Cancel a run whose cancel was requested and whose worker died
        before honouring it (stale lease): no worker will. Only the stale
        sweep calls this, holding the row lock from `stale_running`."""
        res = await self._s.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run_id, AgentRunRow.status == RunStatus.RUNNING.value,
                   AgentRunRow.cancel_requested_at.is_not(None))
            .values(status=RunStatus.CANCELLED.value, lease_token=None, heartbeat_at=None,
                    finished_at=func.now())
        )
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def fail_unowned(self, run_id: str, error: str) -> AgentRunRow | None:
        """An operator's override (S10 runbook): mark a queued or running run
        failed whatever its lease. Its lease is dropped and its dispatch
        version bumped, so a wedged worker that wakes up can write nothing
        more and a queued message is a no-op. The checkpoint is kept: the
        Invitee can resume. None if the run was not queued or running."""
        return (await self._s.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run_id,
                   AgentRunRow.status.in_((RunStatus.QUEUED.value, RunStatus.RUNNING.value)))
            .values(status=RunStatus.FAILED.value, error=error, lease_token=None,
                    heartbeat_at=None, finished_at=func.now(),
                    dispatch_version=AgentRunRow.dispatch_version + 1)
            .returning(AgentRunRow)
        )).scalar_one_or_none()

    async def redispatch(self, run_id: str, *, from_statuses: Sequence[str]) -> int | None:
        """Re-queue a run that is waiting (an Approval decided, a failed run
        resumed): bump its dispatch version so any older message is a no-op,
        and return the new version -- or None if it was not in one of
        `from_statuses` (a concurrent decision already moved it)."""
        row = (await self._s.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == run_id, AgentRunRow.status.in_(tuple(from_statuses)),
                   AgentRunRow.cancel_requested_at.is_(None))
            .values(status=RunStatus.QUEUED.value,
                    dispatch_version=AgentRunRow.dispatch_version + 1,
                    lease_token=None, heartbeat_at=None, error=None, finished_at=None)
            .returning(AgentRunRow.dispatch_version)
        )).first()
        return None if row is None else int(row.dispatch_version)

    async def stale_running(self, *, stale_seconds: int, limit: int = 100) -> list[AgentRunRow]:
        """Runs whose worker was lost: running under a stale lease."""
        rows = await self._s.scalars(
            select(AgentRunRow)
            .where(AgentRunRow.status == RunStatus.RUNNING.value,
                   _stale(AgentRunRow.heartbeat_at, stale_seconds))
            .order_by(AgentRunRow.heartbeat_at.nulls_first())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(rows)

    async def purgeable(self, *, older_than_days: int, limit: int = 200) -> list[str]:
        """Finished runs whose checkpoints are past retention and not purged."""
        rows = await self._s.scalars(
            select(AgentRunRow.id)
            .where(AgentRunRow.status.in_(_TERMINAL),
                   AgentRunRow.checkpoint_purged_at.is_(None),
                   AgentRunRow.finished_at
                   < func.now() - func.make_interval(0, 0, 0, older_than_days))
            .order_by(AgentRunRow.finished_at)
            .limit(limit)
        )
        return list(rows)

    async def mark_purged(self, run_ids: Sequence[str]) -> None:
        if run_ids:
            await self._s.execute(
                update(AgentRunRow).where(AgentRunRow.id.in_(tuple(run_ids)))
                .values(checkpoint_purged_at=func.now())
            )

    # ---------------------------------------------------------------- tasks

    async def set_task_status(
        self, task_id: str, status: TaskStatus, *, error: str | None = None,
        result_ref: str | None = None, tool_calls_delta: int = 0, attempt: bool = False,
    ) -> None:
        values: dict[str, object] = {"status": status.value}
        if status is TaskStatus.RUNNING:
            values["started_at"] = func.coalesce(AgentTaskRow.started_at, func.now())
        if status in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED,
                      TaskStatus.NEEDS_REVIEW):
            values["finished_at"] = func.now()
        if error is not None:
            values["error"] = error
        if result_ref is not None:
            values["result_ref"] = result_ref
        if tool_calls_delta:
            values["tool_calls"] = AgentTaskRow.tool_calls + tool_calls_delta
        if attempt:
            values["attempts"] = AgentTaskRow.attempts + 1
        await self._s.execute(
            update(AgentTaskRow).where(AgentTaskRow.id == task_id).values(**values)
        )

    async def get_task(self, task_id: str) -> AgentTaskRow | None:
        row: AgentTaskRow | None = await self._s.get(AgentTaskRow, task_id,
                                                     populate_existing=True)
        return row

    # ---------------------------------------------------------------- tools

    async def invocation(
        self, run_id: str, step: int, tool_call_id: str
    ) -> AgentToolInvocationRow | None:
        row: AgentToolInvocationRow | None = await self._s.scalar(
            select(AgentToolInvocationRow).where(
                AgentToolInvocationRow.run_id == run_id, AgentToolInvocationRow.step == step,
                AgentToolInvocationRow.tool_call_id == tool_call_id,
            )
        )
        return row

    async def record_invocation(self, row: AgentToolInvocationRow) -> bool:
        """Insert one tool invocation; False if this (run, step, call) was
        already recorded -- a resumed step re-recording a call it made."""
        values = {c.key: getattr(row, c.key) for c in AgentToolInvocationRow.__table__.columns
                  if c.key != "created_at"}
        res = await self._s.execute(
            pg_insert(AgentToolInvocationRow).values(**values)
            .on_conflict_do_nothing(constraint="uq_agent_tool_invocation_call")
            .returning(AgentToolInvocationRow.id)
        )
        return res.first() is not None

    async def invocations(self, run_id: str) -> list[AgentToolInvocationRow]:
        rows = await self._s.scalars(
            select(AgentToolInvocationRow).where(AgentToolInvocationRow.run_id == run_id)
            .order_by(AgentToolInvocationRow.step, AgentToolInvocationRow.ordinal)
        )
        return list(rows)

    # ---------------------------------------------------------------- approvals

    async def request_approval(
        self, *, run_id: str, tool_call_key: str, action: str, arguments_summary: str
    ) -> AgentApprovalRow:
        """The run's Approval for this tool call, created on first request.
        Idempotent: a resumed step re-requesting the same call gets the same
        row (and its decision, if one was made)."""
        await self._s.execute(
            pg_insert(AgentApprovalRow).values(
                id=str(uuid.uuid4()), run_id=run_id, tool_call_key=tool_call_key, action=action,
                arguments_summary=arguments_summary, status=ApprovalStatus.PENDING.value,
            ).on_conflict_do_nothing(constraint="uq_agent_approval_call")
        )
        row = await self._s.scalar(
            select(AgentApprovalRow).where(AgentApprovalRow.run_id == run_id,
                                           AgentApprovalRow.tool_call_key == tool_call_key)
            .execution_options(populate_existing=True)
        )
        assert row is not None
        return row

    async def approval(self, run_id: str, approval_id: str) -> AgentApprovalRow | None:
        row: AgentApprovalRow | None = await self._s.scalar(
            select(AgentApprovalRow).where(AgentApprovalRow.run_id == run_id,
                                           AgentApprovalRow.id == approval_id)
            .execution_options(populate_existing=True)
        )
        return row

    async def approvals(self, run_id: str) -> list[AgentApprovalRow]:
        rows = await self._s.scalars(
            select(AgentApprovalRow).where(AgentApprovalRow.run_id == run_id)
            .order_by(AgentApprovalRow.created_at, AgentApprovalRow.id)
        )
        return list(rows)

    async def decide_approval(
        self, run_id: str, approval_id: str, *, approve: bool, user_id: str,
        note: str | None = None,
    ) -> bool:
        """Record a decision (and its optional note) on a pending Approval.
        False if it was not pending (decided already, or withdrawn)."""
        res = await self._s.execute(
            update(AgentApprovalRow)
            .where(AgentApprovalRow.id == approval_id, AgentApprovalRow.run_id == run_id,
                   AgentApprovalRow.status == ApprovalStatus.PENDING.value)
            .values(status=(ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED).value,
                    decided_by=user_id, decided_at=func.now(), note=note)
        )
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def user_email(self, user_id: str) -> str | None:
        """Who decided an Approval, as the chat names them."""
        email: str | None = await self._s.scalar(
            select(AppUser.email).where(AppUser.id == user_id))
        return email

    async def withdraw_pending_approvals(self, run_id: str) -> None:
        await self._s.execute(
            update(AgentApprovalRow)
            .where(AgentApprovalRow.run_id == run_id,
                   AgentApprovalRow.status == ApprovalStatus.PENDING.value)
            .values(status=ApprovalStatus.WITHDRAWN.value, decided_at=func.now())
        )


# --------------------------------------------------------------------------
# API job leases -- the same claim/renew discipline, on `api_job`.
# --------------------------------------------------------------------------


class JobLeaseRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def claim(self, job_id: str, *, lease_token: str, stale_seconds: int) -> bool:
        res = (await self._s.execute(
            update(ApiJob)
            .where(ApiJob.id == job_id,
                   or_(ApiJob.status == "queued",
                       and_(ApiJob.status == "running", _stale(ApiJob.heartbeat_at,
                                                               stale_seconds))))
            .values(status="running", lease_token=lease_token, heartbeat_at=func.now())
            .returning(ApiJob.id)
        )).first()
        return res is not None

    async def renew(self, job_id: str, lease_token: str) -> None:
        res = await self._s.execute(
            update(ApiJob)
            .where(ApiJob.id == job_id, ApiJob.lease_token == lease_token,
                   ApiJob.status == "running")
            .values(heartbeat_at=func.now())
        )
        if res.rowcount != 1:  # type: ignore[attr-defined]
            raise LeaseLost(job_id)

    async def stale_running(self, *, stale_seconds: int, limit: int = 100) -> list[ApiJob]:
        """Jobs a lost worker left running. Ask jobs are excluded: their
        Agent run is what is resumed."""
        rows = await self._s.scalars(
            select(ApiJob)
            .where(ApiJob.status == "running", ApiJob.kind != "ask",
                   ApiJob.heartbeat_at.is_not(None),
                   _stale(ApiJob.heartbeat_at, stale_seconds))
            .order_by(ApiJob.heartbeat_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(rows)


# --------------------------------------------------------------------------
# The outbox (ADR-0010).
# --------------------------------------------------------------------------


class OutboxRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def add(self, topic: str, payload: Mapping[str, object]) -> str:
        """Owe one message. Call inside the transaction that creates what the
        message names, so the two commit or vanish together."""
        event_id = str(uuid.uuid4())
        self._s.add(OutboxEventRow(id=event_id, topic=topic, payload=dict(payload), attempts=0))
        await self._s.flush()
        return event_id

    async def lock_unsent(
        self, *, limit: int, ids: Sequence[str] | None = None
    ) -> list[OutboxEventRow]:
        """Unsent, due rows, locked for this transaction. SKIP LOCKED lets
        two relays (or a relay and the API's fast path) share the backlog
        without either publishing a row the other is publishing."""
        stmt = (
            select(OutboxEventRow)
            .where(OutboxEventRow.published_at.is_(None),
                   OutboxEventRow.available_at <= func.now())
        )
        if ids is not None:
            stmt = stmt.where(OutboxEventRow.id.in_(tuple(ids)))
        rows = await self._s.scalars(
            stmt.order_by(OutboxEventRow.available_at, OutboxEventRow.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(rows)

    async def mark_published(self, event_id: str) -> None:
        await self._s.execute(
            update(OutboxEventRow).where(OutboxEventRow.id == event_id)
            .values(published_at=func.now(), attempts=OutboxEventRow.attempts + 1,
                    last_error=None)
        )

    async def mark_failed(self, event_id: str, error: str, *, retry_in_seconds: int) -> None:
        await self._s.execute(
            update(OutboxEventRow).where(OutboxEventRow.id == event_id)
            .values(attempts=OutboxEventRow.attempts + 1, last_error=error[:2000],
                    available_at=func.now()
                    + func.make_interval(0, 0, 0, 0, 0, 0, retry_in_seconds))
        )

    async def has_unsent(self, topic: str, key: str, value: str) -> bool:
        """Whether a message for this target is already owed (the stale
        sweep must not pile up re-dispatches of one run)."""
        found = await self._s.scalar(
            select(OutboxEventRow.id).where(
                OutboxEventRow.topic == topic, OutboxEventRow.published_at.is_(None),
                OutboxEventRow.payload[key].astext == value,
            ).limit(1)
        )
        return found is not None

    async def backlog(self) -> int:
        return int(await self._s.scalar(
            select(func.count()).select_from(OutboxEventRow)
            .where(OutboxEventRow.published_at.is_(None))
        ) or 0)
