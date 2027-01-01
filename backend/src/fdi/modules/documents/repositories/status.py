"""What is on record about the processing of some Reports (`StatusRepository`; E2 spec §9).
Every read takes all the Reports at once: a page of them costs as many queries as one.

Technical error texts are not read here, so nothing made from these rows can show one."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import ColumnElement, and_, case, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from fdi.modules.documents.domain.attempts import counted
from fdi.modules.documents.domain.batch import HELD, BatchStatus, PauseReason
from fdi.modules.documents.domain.health import BreakerState, Service
from fdi.modules.documents.models import (
    Document,
    OcrOperation,
    PaidAnswer,
    ProcessingBatch,
    ProcessingRun,
    ServiceHealth,
    StageRun,
    StageStatus,
)
from fdi.modules.documents.repositories.batches import held_back
from fdi.modules.facts.models import FinancialProjection


@dataclass(frozen=True)
class StepRow:
    """One attempt at one step. `same_kind`: how many attempts that count
    (`counted`) ended in the same way, while its Processing run is open."""

    id: str
    stage: str
    status: str
    attempt: int
    run_id: str | None
    asked_at: datetime
    began_at: datetime
    ended_at: datetime
    available_at: datetime | None
    error_kind: str | None
    same_kind: int
    gaps: Mapping[str, object] | None
    input_hash: str | None
    stage_version: int | None
    output_hash: str | None
    artifact_key: str | None


@dataclass(frozen=True)
class StepRows:
    """The latest attempt over all Processing runs, and the latest that ended each way."""

    latest: StepRow
    done: StepRow | None = None
    failed: StepRow | None = None


@dataclass(frozen=True)
class BatchRef:
    """The Batch a Processing run belongs to. `held`: it keeps what the run has queued from
    starting, which is not so for all of it (`held_back`)."""

    id: str
    name: str
    status: BatchStatus
    held: bool
    pause_reason: str | None = None

    @property
    def at_limit(self) -> bool:
        """It has reached its spending limit, and holds back what has to pay."""
        return (self.status == BatchStatus.PAUSED
                and self.pause_reason == PauseReason.SPENDING_LIMIT)


@dataclass(frozen=True)
class RunRow:
    id: str
    plan: tuple[str, ...]
    requested_steps: tuple[str, ...]
    retry_of: str | None
    requested_at: datetime
    open: bool
    batch: BatchRef | None = None


@dataclass(frozen=True)
class ReportRows:
    """`figures_stored`: its Financial facts are there, whichever way they were made.
    `runs`: oldest first. `runs_cost_inr`: what they cost together. `ahead`: how many
    unfinished Reports go before this one; None if none of its runs is open."""

    doc_id: str
    link_status: str | None
    figures_stored: bool
    steps: Mapping[str, StepRows]
    runs: tuple[RunRow, ...] = ()
    runs_cost_inr: float = 0.0
    ahead: int | None = None


@dataclass(frozen=True)
class Outage:
    """A service that is away. `test_step_id`: the step that tries it now."""

    since: datetime | None
    test_step_id: str | None = None


@dataclass(frozen=True)
class _Attempt:
    attempt: int
    error_kind: str | None


def _goes_on(run: type[ProcessingRun], *statuses: StageStatus) -> ColumnElement[bool]:
    """Whether the run has a step in one of these that its Batch lets start. One that may have
    to pay does not count while the Batch is at its spending limit."""
    return (select(StageRun.id)
            .where(StageRun.processing_run_id == run.id, StageRun.status.in_(statuses),
                   ~held_back(or_may_pay=True))
            .correlate(run).exists())


class StatusRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def now(self) -> datetime:
        at: datetime = (await self._s.execute(select(func.clock_timestamp()))).scalar_one()
        return at

    async def reports(self, doc_ids: Collection[str]) -> dict[str, ReportRows]:
        """Without those that do not exist. Four queries."""
        if not doc_ids:
            return {}
        documents = (await self._s.execute(
            select(Document.id, Document.link_status,
                   and_(FinancialProjection.status == "projected",
                        FinancialProjection.observation_count > 0))
            .outerjoin(FinancialProjection, FinancialProjection.doc_id == Document.id)
            .where(Document.id.in_(list(doc_ids))))).all()
        steps = await self._steps(doc_ids)
        runs, costs, ahead = await self._runs(doc_ids)
        return {
            doc_id: ReportRows(
                doc_id=doc_id, link_status=link_status, figures_stored=bool(stored),
                steps=steps.get(doc_id, {}), runs=tuple(runs.get(doc_id, ())),
                runs_cost_inr=costs.get(doc_id, 0.0), ahead=ahead.get(doc_id))
            for doc_id, link_status, stored in documents}

    async def _steps(self, doc_ids: Collection[str]) -> dict[str, dict[str, StepRows]]:
        began = func.coalesce(StageRun.started_at, StageRun.created_at)
        # As `completed_history` and `latest_run` order them.
        order = case((StageRun.status == StageStatus.DONE, began), else_=StageRun.created_at)
        ranked = (
            select(
                StageRun.doc_id, StageRun.id, StageRun.stage_name, StageRun.status,
                StageRun.attempt, StageRun.processing_run_id, StageRun.created_at,
                began.label("began_at"), StageRun.updated_at, StageRun.available_at,
                StageRun.error_kind, literal(1).label("same_kind"),
                StageRun.gaps, StageRun.input_hash, StageRun.stage_version,
                StageRun.output_hash, StageRun.artifact_key,
                func.row_number().over(
                    partition_by=(StageRun.doc_id, StageRun.stage_name, StageRun.status),
                    order_by=(order.desc(), StageRun.id.desc())).label("rn"))
            .where(StageRun.doc_id.in_(list(doc_ids))).subquery())
        found: dict[str, dict[str, dict[str, StepRow]]] = {}
        for doc_id, *columns, _ in await self._s.execute(
                select(ranked).where(ranked.c.rn == 1)):
            row = StepRow(*columns)
            found.setdefault(doc_id, {}).setdefault(row.stage, {})[row.status] = row
        attempts = await self._attempts(doc_ids)
        for doc_id, stages in found.items():
            for stage, rows in stages.items():
                failed = rows.get(StageStatus.FAILED)
                if failed is not None and (made := attempts.get((doc_id, stage))):
                    rows[StageStatus.FAILED] = replace(failed, same_kind=sum(
                        a.error_kind == failed.error_kind for a in counted(made)))
        return {doc_id: {stage: StepRows(
                    latest=max(rows.values(), key=lambda r: (r.asked_at, r.id)),
                    done=rows.get(StageStatus.DONE), failed=rows.get(StageStatus.FAILED))
                    for stage, rows in stages.items()}
                for doc_id, stages in found.items()}

    async def _attempts(
        self, doc_ids: Collection[str]
    ) -> dict[tuple[str, str], list[_Attempt]]:
        """Those of open Processing runs, newest first, by (Report, step)."""
        rows = await self._s.execute(
            select(StageRun.doc_id, StageRun.stage_name, StageRun.attempt, StageRun.error_kind)
            .join(ProcessingRun, ProcessingRun.id == StageRun.processing_run_id)
            .where(StageRun.doc_id.in_(list(doc_ids)), ProcessingRun.finished_at.is_(None))
            .order_by(StageRun.created_at.desc(), StageRun.id.desc()))
        found: dict[tuple[str, str], list[_Attempt]] = {}
        for doc_id, stage, attempt, kind in rows:
            found.setdefault((doc_id, stage), []).append(_Attempt(attempt, kind))
        return found

    async def _runs(
        self, doc_ids: Collection[str]
    ) -> tuple[dict[str, list[RunRow]], dict[str, float], dict[str, int]]:
        earlier = aliased(ProcessingRun)
        its_batch = aliased(ProcessingBatch)
        everyday, sooner = earlier.batch_id.is_(None), or_(
            earlier.requested_at < ProcessingRun.requested_at,
            and_(earlier.requested_at == ProcessingRun.requested_at,
                 earlier.id < ProcessingRun.id))
        # As `DispatchRepository.open_steps` sends them: everyday Reports before Batches.
        # Of a paused Batch, those that go on with what it does not hold back.
        takes_part = or_(
            its_batch.status == BatchStatus.RUNNING,
            and_(its_batch.status == BatchStatus.PAUSED,
                 _goes_on(earlier, StageStatus.QUEUED, StageStatus.RUNNING)))
        before = (select(func.count()).select_from(earlier)
                  .outerjoin(its_batch, its_batch.id == earlier.batch_id)
                  .where(earlier.finished_at.is_(None), earlier.doc_id.is_not(None),
                         or_(and_(everyday, or_(ProcessingRun.batch_id.is_not(None), sooner)),
                             and_(takes_part,
                                  ProcessingRun.batch_id.is_not(None), sooner)))
                  .correlate(ProcessingRun).scalar_subquery())
        goes_on = _goes_on(ProcessingRun, StageStatus.QUEUED)
        runs: dict[str, list[RunRow]] = {}
        costs: dict[str, float] = {}
        ahead: dict[str, int] = {}
        for run, count, batch_name, batch_status, pause_reason, free in await self._s.execute(
                select(ProcessingRun,
                       case((ProcessingRun.finished_at.is_(None), before), else_=None),
                       ProcessingBatch.name, ProcessingBatch.status,
                       ProcessingBatch.pause_reason, goes_on)
                .outerjoin(ProcessingBatch, ProcessingBatch.id == ProcessingRun.batch_id)
                .where(ProcessingRun.doc_id.in_(list(doc_ids)))
                .order_by(ProcessingRun.requested_at, ProcessingRun.id)
                .execution_options(populate_existing=True)):
            runs.setdefault(run.doc_id, []).append(RunRow(
                id=run.id, plan=tuple(run.plan), requested_steps=tuple(run.requested_steps),
                retry_of=run.retry_of, requested_at=run.requested_at,
                open=run.finished_at is None,
                batch=(BatchRef(run.batch_id, batch_name, BatchStatus(batch_status),
                                held=batch_status in HELD and not free,
                                pause_reason=pause_reason)
                       if run.batch_id is not None else None)))
            costs[run.doc_id] = costs.get(run.doc_id, 0.0) + float(run.cost_inr)
            if count is not None:
                ahead[run.doc_id] = int(count)
        return runs, costs, ahead

    async def outages(self) -> dict[Service, Outage]:
        rows = await self._s.execute(
            select(ServiceHealth.service, ServiceHealth.unavailable_since,
                   ServiceHealth.test_step_id)
            .where(ServiceHealth.state != BreakerState.CLOSED))
        return {Service(service): Outage(since, test) for service, since, test in rows}

    async def answers(
        self, stage: str, since: Mapping[str, datetime | None]
    ) -> dict[str, int]:
        """How many answers are saved for this step, by Report: all of them, or those
        since a time."""
        if not since:
            return {}
        wanted = or_(*(
            and_(PaidAnswer.doc_id == doc_id, *([PaidAnswer.created_at >= at] if at else []))
            for doc_id, at in since.items()))
        rows = await self._s.execute(
            select(PaidAnswer.doc_id, func.count())
            .where(PaidAnswer.stage_name == stage, wanted).group_by(PaidAnswer.doc_id))
        return {doc_id: int(n) for doc_id, n in rows}

    async def pages_sent(self, doc_ids: Collection[str]) -> dict[str, int]:
        """The pages of the PDF, as they were counted when it was sent to OCR."""
        if not doc_ids:
            return {}
        rows = await self._s.execute(
            select(OcrOperation.doc_id, func.max(OcrOperation.pages))
            .where(OcrOperation.doc_id.in_(list(doc_ids)), OcrOperation.pages.is_not(None))
            .group_by(OcrOperation.doc_id))
        return {doc_id: int(pages) for doc_id, pages in rows}
