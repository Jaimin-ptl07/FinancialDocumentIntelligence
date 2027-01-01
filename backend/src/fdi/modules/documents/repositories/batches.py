"""Batches, and what it means for a step that its Batch holds it back (`BatchRepository`;
E2 spec §4.1, §4.2). The caller owns the transaction. Every time here is the database's.

A change locks the Batch's row, which its Reports share. It is the last lock of every
transaction: whoever holds it waits for no other, and commits soon. So a Report is locked
before its Batch, and a service's row too (`repositories/health.py`)."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import ColumnElement, and_, case, extract, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.domain.batch import HELD, NEEDS_INR, BatchStatus, PauseReason
from fdi.modules.documents.domain.health import PAID_STAGES
from fdi.modules.documents.domain.ocr_operation import (
    ASSUMED_PAGES,
    OPEN_STATES,
    RESULT_KEPT,
    OcrState,
)
from fdi.modules.documents.models import (
    OcrOperation,
    ProcessingBatch,
    ProcessingRun,
    StageRun,
    StageStatus,
)
from fdi.modules.usage import ocr_counted

_ACTIVE: Final = (BatchStatus.RUNNING, BatchStatus.PAUSED)


def held_back(*, or_may_pay: bool = False) -> ColumnElement[bool]:
    """Whether the Batch of a `stage_run` row keeps it from starting: no place is given to
    it, nothing is paid for it, and it waits for no service.

    Not an `ocr` whose PDF Azure has accepted, while the Batch is paused. It only collects
    what is paid for, and after a day the result would be gone and paid for again.

    A Batch at its spending limit holds back only the steps that have to pay. A step finds
    that out by itself: its saved answers may be all it needs. So each is let through once,
    and is marked when it gives its place back (`StepRepository.give_back`). With
    `or_may_pay` every step that asks Azure counts as held back then, marked or not."""
    collects = and_(
        StageRun.stage_name == "ocr",
        select(OcrOperation.id).where(
            OcrOperation.doc_id == StageRun.doc_id, OcrOperation.state == OcrState.ACCEPTED,
            OcrOperation.token.is_not(None),
            OcrOperation.submitted_at > func.clock_timestamp() - RESULT_KEPT,
        ).correlate(StageRun).exists())
    has_to_pay = (StageRun.stage_name.in_(sorted(PAID_STAGES)) if or_may_pay
                  else StageRun.error_kind == PauseReason.SPENDING_LIMIT)
    holds_all = ProcessingBatch.pause_reason.is_distinct_from(PauseReason.SPENDING_LIMIT)
    return (
        select(ProcessingBatch.id)
        .join(ProcessingRun, ProcessingRun.batch_id == ProcessingBatch.id)
        .where(ProcessingRun.id == StageRun.processing_run_id,
               or_(ProcessingBatch.status == BatchStatus.DRAFT,
                   and_(ProcessingBatch.status == BatchStatus.PAUSED, ~collects,
                        or_(holds_all, func.coalesce(has_to_pay, False)))))
        .correlate(StageRun).exists())


def in_batch() -> ColumnElement[bool]:
    """Whether a `stage_run` row belongs to a Batch."""
    return (select(ProcessingRun.id)
            .where(ProcessingRun.id == StageRun.processing_run_id,
                   ProcessingRun.batch_id.is_not(None))
            .correlate(StageRun).exists())


def due_since() -> ColumnElement[datetime]:
    """Since when a `stage_run` row could have run. While its Batch held it back it could
    not, and waited for nothing that may have been away."""
    resumed = (
        select(ProcessingBatch.resumed_at)
        .join(ProcessingRun, ProcessingRun.batch_id == ProcessingBatch.id)
        .where(ProcessingRun.id == StageRun.processing_run_id)
        .correlate(StageRun).scalar_subquery())
    since: ColumnElement[datetime] = func.greatest(  # which passes over a NULL
        func.coalesce(StageRun.owed_since, StageRun.available_at, StageRun.created_at), resumed)
    return since


@dataclass(frozen=True)
class BatchRow:
    id: str
    name: str
    owner_id: str
    status: BatchStatus
    pause_reason: str | None
    spending_limit_inr: Decimal
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True)
class Standing:
    """How the Batch of a running step stands. `room_inr`: what it may still spend."""

    batch_id: str
    status: BatchStatus
    pause_reason: str | None
    room_inr: Decimal


@dataclass(frozen=True)
class BatchTotals:
    """`outcomes`: how many Reports ended how; those under `None` have not ended."""

    outcomes: dict[str | None, int] = field(default_factory=dict)
    spent_inr: Decimal = Decimal(0)


@dataclass(frozen=True)
class BatchReport:
    """One Report of a Batch. `doc_id` is None once it is deleted. `minutes`: from the start
    of its first step to its end, or to now. If it was retried or added again there, minutes
    and cost are those of all its runs, and the rest is of the last (`run_id`). `failures`:
    (step, kind of failure)."""

    run_id: str
    doc_id: str | None
    filename: str | None
    outcome: str | None
    minutes: float | None
    cost_inr: Decimal
    failures: tuple[tuple[str, str], ...]


def _room() -> ColumnElement[Decimal]:
    """The limit of a `processing_batch` row, without what its Processing runs have cost and
    what the PDFs they sent are expected to cost: those that Azure has, or may have. One that
    was counted already, as its step stopped, is in the cost.

    One expression, so read in one statement: a charge moves from one sum to the other in a
    commit, and is never seen in both or in neither."""
    spent = (
        select(func.coalesce(func.sum(ProcessingRun.cost_inr), 0))
        .where(ProcessingRun.batch_id == ProcessingBatch.id)
        .correlate(ProcessingBatch).scalar_subquery())
    being_read = (
        select(func.coalesce(func.sum(
            func.coalesce(OcrOperation.pages, ASSUMED_PAGES) * OcrOperation.page_price_inr), 0))
        .join(StageRun, StageRun.id == OcrOperation.stage_run_id)
        .join(ProcessingRun, ProcessingRun.id == StageRun.processing_run_id)
        .where(ProcessingRun.batch_id == ProcessingBatch.id,
               OcrOperation.state.in_(OPEN_STATES),
               ~ocr_counted(OcrOperation.id.expression))
        .correlate(ProcessingBatch).scalar_subquery())
    room: ColumnElement[Decimal] = ProcessingBatch.spending_limit_inr - spent - being_read
    return room


_COLUMNS: Final = (
    ProcessingBatch.id, ProcessingBatch.name, ProcessingBatch.owner_id, ProcessingBatch.status,
    ProcessingBatch.pause_reason, ProcessingBatch.spending_limit_inr,
    ProcessingBatch.created_at, ProcessingBatch.started_at, ProcessingBatch.finished_at)


class BatchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def create(
        self, batch_id: str, *, name: str, owner_id: str, spending_limit_inr: Decimal
    ) -> None:
        self._s.add(ProcessingBatch(
            id=batch_id, name=name, owner_id=owner_id, status=BatchStatus.DRAFT,
            spending_limit_inr=spending_limit_inr))
        await self._s.flush()

    async def lock(self, batch_id: str) -> ProcessingBatch | None:
        """The Batch as it is now, which nobody else changes until the transaction ends."""
        batch: ProcessingBatch | None = await self._s.scalar(
            select(ProcessingBatch).where(ProcessingBatch.id == batch_id)
            .with_for_update(key_share=True).execution_options(populate_existing=True))
        return batch

    async def start_now(self, batch: ProcessingBatch) -> None:
        """Start it, go on with it, or open it again."""
        now = func.clock_timestamp()
        if batch.status == BatchStatus.DRAFT:
            batch.started_at = now
        batch.status, batch.pause_reason, batch.resumed_at = BatchStatus.RUNNING, None, now
        batch.finished_at = None
        await self._s.flush()

    async def pause_now(self, batch: ProcessingBatch, reason: PauseReason) -> None:
        batch.status, batch.pause_reason = BatchStatus.PAUSED, reason
        await self._s.flush()

    async def let_free_steps_go(self, batch: ProcessingBatch) -> None:
        """A person ends their pause, and there is no money to go on with: from now on only
        the spending limit holds it."""
        batch.resumed_at = func.clock_timestamp()
        await self.pause_now(batch, PauseReason.SPENDING_LIMIT)

    async def finish_if_done(self, batch_id: str) -> None:
        """Call it in the transaction that ended a Processing run of the Batch, as the last
        thing that takes a lock. Two that end at the same moment wait for each other here,
        and the second sees the end of the first. So does whoever adds a Report."""
        batch = await self.lock(batch_id)
        if batch is None or batch.status not in _ACTIVE or await self.open_runs(batch_id):
            return
        batch.status, batch.pause_reason = BatchStatus.FINISHED, None
        batch.finished_at = func.clock_timestamp()
        await self._s.flush()

    async def open_runs(self, batch_id: str) -> int:
        return await self._s.scalar(
            select(func.count()).select_from(ProcessingRun)
            .where(ProcessingRun.batch_id == batch_id,
                   ProcessingRun.finished_at.is_(None))) or 0

    async def has_report(self, batch_id: str, doc_id: str) -> bool:
        return bool(await self._s.scalar(
            select(ProcessingRun.id).where(
                ProcessingRun.batch_id == batch_id, ProcessingRun.doc_id == doc_id).limit(1)))

    # -- what a request or a worker asks; none of it locks ------------------------

    async def holding(self, batch_id: str) -> BatchRow | None:
        """The Batch, if it holds its Reports back."""
        batch = await self.get(batch_id)
        return batch if batch is not None and batch.status in HELD else None

    async def holds(self, step_id: str) -> bool:
        return bool(await self._s.scalar(
            select(StageRun.id).where(StageRun.id == step_id, held_back())))

    async def rooms(self, batch_ids: Collection[str]) -> dict[str, Decimal]:
        """What each Batch may still spend (spec §7); below zero once it has spent more."""
        rows = await self._s.execute(
            select(ProcessingBatch.id, _room())
            .where(ProcessingBatch.id.in_(list(batch_ids))))
        return {batch_id: Decimal(room) for batch_id, room in rows}

    async def next_to_pay(self, batch_ids: Collection[str]) -> dict[str, Decimal | None]:
        """Of each Batch with steps that wait for its spending limit, the one that is sent
        first once it goes on: what its PDF is expected to cost, or None for a question to a
        model, whose cost nobody knows. In the order of `DispatchRepository.open_steps`."""
        rows = await self._s.execute(
            select(ProcessingRun.batch_id, StageRun.gaps)
            .join(ProcessingRun, ProcessingRun.id == StageRun.processing_run_id)
            .where(ProcessingRun.batch_id.in_(list(batch_ids)),
                   ProcessingRun.finished_at.is_(None),
                   StageRun.status == StageStatus.QUEUED,
                   StageRun.error_kind == PauseReason.SPENDING_LIMIT)
            .order_by(ProcessingRun.requested_at, ProcessingRun.id, StageRun.created_at,
                      StageRun.id))
        found: dict[str, Decimal | None] = {}
        for batch_id, gaps in rows:
            found.setdefault(
                batch_id, Decimal(str(gaps[NEEDS_INR])) if gaps is not None else None)
        return found

    async def standing(self, step_id: str) -> Standing | None:
        """Of the step's Batch; None for an everyday step."""
        row = (await self._s.execute(
            select(ProcessingBatch.id, ProcessingBatch.status, ProcessingBatch.pause_reason,
                   _room())
            .select_from(StageRun)
            .join(ProcessingRun, ProcessingRun.id == StageRun.processing_run_id)
            .join(ProcessingBatch, ProcessingBatch.id == ProcessingRun.batch_id)
            .where(StageRun.id == step_id))).one_or_none()
        if row is None:
            return None
        batch_id, status, reason, room = row
        return Standing(batch_id, BatchStatus(status), reason, Decimal(room))

    # -- what an admin sees --------------------------------------------------------

    async def get(self, batch_id: str) -> BatchRow | None:
        row = (await self._s.execute(
            select(*_COLUMNS).where(ProcessingBatch.id == batch_id))).one_or_none()
        return _batch(row) if row is not None else None

    async def page(self, *, limit: int, offset: int) -> tuple[list[BatchRow], int]:
        """Newest first, and how many there are."""
        rows = await self._s.execute(
            select(*_COLUMNS)
            .order_by(ProcessingBatch.created_at.desc(), ProcessingBatch.id)
            .limit(limit).offset(offset))
        found = [_batch(row) for row in rows]
        total = await self._s.scalar(select(func.count()).select_from(ProcessingBatch))
        return found, total or 0

    async def totals(self, batch_ids: Collection[str]) -> dict[str, BatchTotals]:
        """Also of Reports that were deleted: their runs keep what they cost. A Report with
        several runs counts once, as the last of them ended."""
        if not batch_ids:
            return {}
        found = {batch_id: BatchTotals() for batch_id in batch_ids}
        runs = (
            select(ProcessingRun.batch_id, ProcessingRun.outcome, ProcessingRun.cost_inr,
                   func.row_number().over(
                       partition_by=(ProcessingRun.batch_id, ProcessingRun.batch_doc_id),
                       order_by=(ProcessingRun.requested_at.desc(), ProcessingRun.id.desc()),
                   ).label("from_last"))
            .where(ProcessingRun.batch_id.in_(list(batch_ids))).subquery())
        rows = await self._s.execute(
            select(runs.c.batch_id, runs.c.outcome,
                   func.sum(case((runs.c.from_last == 1, 1), else_=0)),
                   func.sum(runs.c.cost_inr))
            .group_by(runs.c.batch_id, runs.c.outcome))
        for batch_id, outcome, count, spent in rows:
            sofar = found[str(batch_id)]
            counts = {**sofar.outcomes, outcome: int(count)} if count else sofar.outcomes
            found[str(batch_id)] = BatchTotals(counts, sofar.spent_inr + spent)
        return found

    async def unfinished_reports(self, batch_ids: Collection[str]) -> dict[str, list[str]]:
        """Those each of these Batches still has to process."""
        found: dict[str, list[str]] = {batch_id: [] for batch_id in batch_ids}
        if found:
            for batch_id, doc_id in await self._s.execute(
                    select(ProcessingRun.batch_id, ProcessingRun.doc_id)
                    .where(ProcessingRun.batch_id.in_(list(found)),
                           ProcessingRun.finished_at.is_(None),
                           ProcessingRun.doc_id.is_not(None))):
                found[batch_id].append(doc_id)
        return found

    async def reports(self, batch_id: str) -> Sequence[BatchReport]:
        """In the order they were added."""
        began = (select(func.min(StageRun.started_at))
                 .where(StageRun.processing_run_id == ProcessingRun.id)
                 .correlate(ProcessingRun).scalar_subquery())
        until = func.coalesce(ProcessingRun.finished_at, func.clock_timestamp())
        rows = (await self._s.execute(
            select(ProcessingRun.batch_doc_id, ProcessingRun.id, ProcessingRun.doc_id,
                   ProcessingRun.filename, ProcessingRun.outcome,
                   extract("epoch", until - began) / 60, ProcessingRun.cost_inr)
            .where(ProcessingRun.batch_id == batch_id)
            .order_by(ProcessingRun.requested_at, ProcessingRun.id))).all()
        failures = await self._failures(batch_id)
        found: dict[str | None, BatchReport] = {}
        for report, run_id, doc_id, filename, outcome, took, cost in rows:
            minutes = float(took) if took is not None else None
            if (before := found.get(report)) is not None:
                cost += before.cost_inr
                if before.minutes is not None:
                    minutes = before.minutes + (minutes or 0)
            found[report] = BatchReport(run_id, doc_id, filename, outcome, minutes, cost,
                                        tuple(failures.get(run_id, ())))
        return list(found.values())

    async def _failures(self, batch_id: str) -> dict[str, list[tuple[str, str]]]:
        """By Processing run: the steps whose last attempt failed."""
        rows = await self._s.execute(
            select(StageRun.processing_run_id, StageRun.stage_name, StageRun.status,
                   StageRun.error_kind)
            .join(ProcessingRun, ProcessingRun.id == StageRun.processing_run_id)
            .where(ProcessingRun.batch_id == batch_id)
            .distinct(StageRun.processing_run_id, StageRun.stage_name)
            .order_by(StageRun.processing_run_id, StageRun.stage_name,
                      StageRun.created_at.desc(), StageRun.id.desc()))
        failures: dict[str, list[tuple[str, str]]] = {}
        for run_id, stage, status, kind in rows:
            if status == StageStatus.FAILED:
                failures.setdefault(str(run_id), []).append((stage, kind or ""))
        return failures


def _batch(row: Any) -> BatchRow:
    id_, name, owner, status, reason, limit, created, started, finished = row
    return BatchRow(id_, name, owner, BatchStatus(status), reason, limit, created, started,
                    finished)
