"""The queue as the dispatcher and the recovery read it (`DispatchRepository`; E2 spec
§4.4): every open step of every Report. The caller owns the transaction. Every time here
is the database's."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import (
    ColumnElement,
    Interval,
    SQLColumnExpression,
    and_,
    case,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.db.bounded import IDLE_LIMIT
from fdi.modules.documents.domain.batch import HELD, BatchStatus
from fdi.modules.documents.models import (
    ProcessingBatch,
    ProcessingRun,
    StageRun,
    StageStatus,
)
from fdi.modules.documents.repositories.batches import held_back
from fdi.modules.jobs import stale_heartbeat

# How long to wait for a lock every Report shares, and how long one may be held: a
# dispatcher publishes meanwhile, and a process that froze must not stop every other.
LANE_WAIT: Final = "10s"
LANE_HOLD: Final = IDLE_LIMIT

INTERRUPTED: Final = "interrupted"


@dataclass(frozen=True)
class OpenStep:
    """`sent`: a message for it may still be waiting in the broker. `due`: it may be
    sent now. At most one of `running`, `sent` and `due` is true; none is for a step
    whose time has not come, or that its Batch holds back."""

    id: str
    run_id: str
    stage: str
    correlation_id: str
    running: bool
    sent: bool
    due: bool
    in_batch: bool = False


@dataclass(frozen=True)
class LostStep:
    """A running step no worker will finish. `timed_out`: it was still at work when its
    time limit came, so its worker did not merely disappear."""

    id: str
    run_id: str
    doc_id: str
    stage: str
    attempt: int
    correlation_id: str
    timed_out: bool


def _ago(seconds: float | ColumnElement[int]) -> ColumnElement[Interval]:
    return func.clock_timestamp() - func.make_interval(0, 0, 0, 0, 0, 0, seconds)


def _unsent(resend_after_seconds: int) -> ColumnElement[bool]:
    return and_(
        StageRun.status == StageStatus.QUEUED,
        or_(StageRun.available_at.is_(None), StageRun.available_at <= func.clock_timestamp()),
        or_(StageRun.dispatched_at.is_(None),
            StageRun.dispatched_at <= _ago(resend_after_seconds)),
    )


async def lock_for_all(s: AsyncSession, name: str) -> None:
    """Take a lock all Reports share, until the transaction ends."""
    await _limit_waits(s)
    await s.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(name, 0))))


async def _limit_waits(s: AsyncSession) -> None:
    await s.execute(select(
        func.set_config("lock_timeout", LANE_WAIT, True),
        func.set_config("idle_in_transaction_session_timeout", LANE_HOLD, True)))


@dataclass(frozen=True)
class OpenRun:
    """`held`: its Batch has not started, or is paused."""

    doc_id: str
    plan: Sequence[str]
    requested_steps: Sequence[str]
    held: bool = False


class DispatchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    # -- sending -----------------------------------------------------------------

    async def lock_lane(self, lane: str) -> None:
        """One dispatcher at a time per lane, until the transaction ends."""
        await lock_for_all(self._s, f"dispatch:{lane}")

    async def try_lock_lane(self, lane: str) -> bool:
        """The same without waiting: False if another dispatcher has it."""
        await _limit_waits(self._s)
        return bool(await self._s.scalar(select(
            func.pg_try_advisory_xact_lock(func.hashtextextended(f"dispatch:{lane}", 0)))))

    async def open_steps(self, resend_after_seconds: int) -> Sequence[OpenStep]:
        """In the order they are to be sent. Everyday requests come before Batches, and go by
        when each became due. One whose message was never claimed is ordered by when that
        was sent, so a step no worker can claim does not keep the others out.

        Batches go Report by Report, in the order these were added: a Batch that is paused
        or has spent its limit then leaves Reports that can be used, and not many that are
        only read. A step that is not due lets the next Report's go first. One whose message
        was never claimed comes after all others for as long again as it was waited for, so
        it neither keeps them out nor waits for them without end."""
        queued = StageRun.status == StageStatus.QUEUED
        unsent, held = _unsent(resend_after_seconds), held_back()
        batch = ProcessingRun.batch_id.is_not(None)

        def of_batch(key: SQLColumnExpression[Any]) -> ColumnElement[Any]:
            return case((batch, key))  # NULL for every everyday step, so it does not count

        rows = await self._s.execute(
            select(StageRun.id, StageRun.processing_run_id, StageRun.stage_name,
                   StageRun.correlation_id, StageRun.status,
                   and_(queued, StageRun.dispatched_at.is_not(None),
                        StageRun.dispatched_at > _ago(resend_after_seconds)), unsent,
                   batch, held)
            .join(ProcessingRun, ProcessingRun.id == StageRun.processing_run_id)
            .where(StageRun.status.in_((StageStatus.QUEUED, StageStatus.RUNNING)))
            .order_by(batch,  # false comes first
                      of_batch(func.coalesce(
                          StageRun.dispatched_at > _ago(2 * resend_after_seconds), False)),
                      of_batch(ProcessingRun.requested_at), of_batch(ProcessingRun.id),
                      func.coalesce(StageRun.dispatched_at, StageRun.available_at,
                                    StageRun.created_at),
                      StageRun.created_at, StageRun.id))
        return [
            OpenStep(id=id_, run_id=run_id or "", stage=stage, correlation_id=correlation or "",
                     running=status == StageStatus.RUNNING, sent=bool(sent) and not held,
                     due=bool(due) and not held, in_batch=bool(batch))
            for id_, run_id, stage, correlation, status, sent, due, batch, held in rows
        ]

    async def lock_unsent(self, ids: Sequence[str], resend_after_seconds: int) -> set[str]:
        """Those of `ids` that are still to be sent. No worker can claim one before this
        transaction ends; one being claimed right now is left out."""
        return set(await self._s.scalars(
            select(StageRun.id)
            .where(StageRun.id.in_(ids), _unsent(resend_after_seconds))
            .with_for_update(skip_locked=True)))

    async def mark_sent(self, ids: Sequence[str]) -> None:
        now = func.clock_timestamp()
        await self._s.execute(
            update(StageRun).where(StageRun.id.in_(ids))
            .values(dispatched_at=now, updated_at=now)
            .execution_options(synchronize_session=False))

    # -- recovery ----------------------------------------------------------------

    async def try_lock_sweep(self) -> bool:
        """One sweep at a time, until the transaction ends: it may come to hold several
        Batches, and two sweeps could wait for each other's. False if another is at work. One
        whose process froze is ended by Postgres."""
        await self._s.execute(select(
            func.set_config("idle_in_transaction_session_timeout", LANE_HOLD, True)))
        return bool(await self._s.scalar(select(
            func.pg_try_advisory_xact_lock(func.hashtextextended("sweep:steps", 0)))))

    async def lost_steps(
        self, *, lease_seconds: int, time_limits: Mapping[str, int], default_time_limit: int,
        step_id: str | None = None,
    ) -> Sequence[LostStep]:
        """The running steps whose lease went stale, or that ran a whole lease past
        their time limit. With `step_id` only that one, its row locked; none if it is
        no longer lost, or its worker is writing to it now."""
        limit: ColumnElement[int] = case(
            dict(time_limits), value=StageRun.stage_name, else_=default_time_limit,
        ) if time_limits else literal(default_time_limit)
        overran = StageRun.started_at < _ago(limit + lease_seconds)
        # Judged by its last sign of life, not by now: the relay may have been away. The
        # last renewal before the limit ended the process is up to a quarter of the lease
        # older than that, and more if one failed.
        timed_out = StageRun.heartbeat_at >= StageRun.started_at + func.make_interval(
            0, 0, 0, 0, 0, 0, limit - lease_seconds / 2)
        query = select(
            StageRun.id, StageRun.processing_run_id, StageRun.doc_id, StageRun.stage_name,
            StageRun.attempt, StageRun.correlation_id, timed_out,
        ).where(StageRun.processing_run_id.is_not(None),
                StageRun.status == StageStatus.RUNNING,
                or_(stale_heartbeat(StageRun.heartbeat_at, lease_seconds), overran)
        ).order_by(StageRun.started_at, StageRun.id)
        if step_id is not None:
            query = query.where(StageRun.id == step_id).with_for_update(skip_locked=True)
        return [
            LostStep(id_, run_id or "", doc_id, stage, attempt, correlation or "", bool(late))
            for id_, run_id, doc_id, stage, attempt, correlation, late
            in await self._s.execute(query)
        ]

    async def idle_runs(self) -> Sequence[str]:
        """The open Processing runs with nothing queued or running, oldest first. Every
        transaction that ends a step queues the next one or closes the run, so there are
        none unless a row was lost or a Report deleted."""
        return list(await self._s.scalars(
            select(ProcessingRun.id)
            .where(ProcessingRun.finished_at.is_(None),
                   ~select(StageRun.id).where(
                       StageRun.processing_run_id == ProcessingRun.id,
                       StageRun.status.in_((StageStatus.QUEUED, StageStatus.RUNNING)),
                   ).exists())
            .order_by(ProcessingRun.requested_at, ProcessingRun.id)))

    async def open_stages(self) -> dict[str, set[str]]:
        """What is queued or running, by Report; also what an older release left."""
        found: dict[str, set[str]] = {}
        for doc_id, stage in await self._s.execute(
                select(StageRun.doc_id, StageRun.stage_name)
                .where(StageRun.status.in_((StageStatus.QUEUED, StageStatus.RUNNING)))):
            found.setdefault(doc_id, set()).add(stage)
        return found

    async def open_runs(self) -> Sequence[OpenRun]:
        """The open Processing runs whose Report still exists."""
        return [
            OpenRun(doc_id or "", plan, requested, held=status in HELD)
            for doc_id, plan, requested, status in await self._s.execute(
                select(ProcessingRun.doc_id, ProcessingRun.plan, ProcessingRun.requested_steps,
                       ProcessingBatch.status)
                .outerjoin(ProcessingBatch, ProcessingBatch.id == ProcessingRun.batch_id)
                .where(ProcessingRun.finished_at.is_(None), ProcessingRun.doc_id.is_not(None)))]

    async def close_everything(self, error: str) -> None:
        """End every open step, every open Processing run and every Batch."""
        now = func.clock_timestamp()
        await self._s.execute(
            update(StageRun)
            .where(StageRun.status.in_((StageStatus.QUEUED, StageStatus.RUNNING)))
            .values(status=StageStatus.FAILED, error_kind=INTERRUPTED, error=error,
                    lease_token=None, updated_at=now)
            .execution_options(synchronize_session=False))
        await self._s.execute(
            update(ProcessingRun).where(ProcessingRun.finished_at.is_(None))
            .values(finished_at=now, outcome="stopped")
            .execution_options(synchronize_session=False))
        await self._s.execute(
            update(ProcessingBatch).where(ProcessingBatch.status != BatchStatus.FINISHED)
            .values(status=BatchStatus.FINISHED, pause_reason=None, finished_at=now)
            .execution_options(synchronize_session=False))
