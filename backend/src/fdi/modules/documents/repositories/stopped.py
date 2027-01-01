"""The steps that stopped, over all Reports (`StoppedRepository`; E2 spec §5.2). Unlike
`repositories/status.py` it reads the technical error, so what it returns is for admins only."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import ColumnElement, Text, and_, cast, func, literal, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from fdi.modules.companies.models import Company
from fdi.modules.documents.models import Document, ProcessingRun, StageRun, StageStatus

# What a failure from before kinds were recorded is listed under.
UNRECORDED: Final = "unrecorded"
# It waits for an earlier step and did not fail (`FailureKind.OUTDATED_INPUT`).
_OUTDATED: Final = "outdated_input"

# More than is ever shown, so that what is cut off later is cut in text that was checked.
_ERROR_READ: Final = 4000


@dataclass(frozen=True)
class StoppedStep:
    """`error`: its start. `being_processed`: a run of the Report is open that a Retry cannot
    join, as it is none, or a Batch's."""

    id: str
    doc_id: str
    filename: str | None
    company: str | None
    fiscal_year: str | None
    stage: str
    attempt: int
    kind: str
    gaps: Mapping[str, object] | None
    error: str | None
    stopped_at: datetime
    being_processed: bool


@dataclass(frozen=True)
class StoppedCount:
    kind: str
    steps: int
    reports: int


@dataclass(frozen=True)
class StoppedLately:
    """`by_kind`: how many steps. `newest`: when the last of them stopped."""

    steps: int
    reports: int
    by_kind: Mapping[str, int]
    newest: datetime


def is_stopped() -> ColumnElement[bool]:
    """Whether a `stage_run` row is a step that stopped: the latest attempt over all runs,
    failed, and not to be made again. As `StepFacts.stopped` and `_step_status` have it."""
    later, open_run = aliased(StageRun), aliased(ProcessingRun)
    named = literal('%"') + StageRun.stage_name + literal('"%')  # in a JSON list of names
    attempted_later = select(later.id).where(
        later.doc_id == StageRun.doc_id, later.stage_name == StageRun.stage_name,
        or_(later.created_at > StageRun.created_at,
            and_(later.created_at == StageRun.created_at, later.id > StageRun.id)),
    ).correlate(StageRun).exists()
    still_to_come = select(open_run.id).where(
        open_run.doc_id == StageRun.doc_id, open_run.finished_at.is_(None),
        or_(cast(open_run.requested_steps, Text).like(named),
            and_(StageRun.processing_run_id.is_distinct_from(open_run.id),
                 cast(open_run.plan, Text).like(named))),
    ).correlate(StageRun).exists()
    return and_(
        StageRun.status == StageStatus.FAILED,
        # Without a kind it has failed too, which `!=` would leave out.
        StageRun.error_kind.is_distinct_from(_OUTDATED),
        ~attempted_later, ~still_to_come)


def _kind() -> ColumnElement[str]:
    # Written out: Postgres takes two parameters for two values, and refuses the grouping.
    return func.coalesce(StageRun.error_kind, literal_column(f"'{UNRECORDED}'"))


class StoppedRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def page(
        self, *, kind: str | None, after: tuple[datetime, str] | None, limit: int
    ) -> list[StoppedStep]:
        """The last to stop first, from just after the one that stopped at `after`."""
        query = (
            select(StageRun.id, StageRun.doc_id, Document.filename, Company.name,
                   Document.fiscal_year, StageRun.stage_name, StageRun.attempt, _kind(),
                   StageRun.gaps, func.substr(StageRun.error, 1, _ERROR_READ),
                   StageRun.updated_at, ProcessingRun.id.is_not(None))
            .join(Document, Document.id == StageRun.doc_id)
            .outerjoin(Company, Company.id == Document.company_id)
            .outerjoin(ProcessingRun, and_(
                ProcessingRun.doc_id == StageRun.doc_id, ProcessingRun.finished_at.is_(None),
                or_(ProcessingRun.retry_of.is_(None), ProcessingRun.batch_id.is_not(None))))
            .where(is_stopped())
            .order_by(StageRun.updated_at.desc(), StageRun.id.desc()).limit(limit))
        if kind is not None:
            query = query.where(_kind() == kind)
        if after is not None:
            at, step_id = after
            query = query.where(or_(
                StageRun.updated_at < at,
                and_(StageRun.updated_at == at, StageRun.id < step_id)))
        return [StoppedStep(*columns) for columns in await self._s.execute(query)]

    async def counts(self) -> list[StoppedCount]:
        """By kind, the most frequent first."""
        steps = func.count()
        return [StoppedCount(kind, int(n), int(reports)) for kind, n, reports in
                await self._s.execute(
                    select(_kind(), steps, func.count(StageRun.doc_id.distinct()))
                    .where(is_stopped()).group_by(_kind()).order_by(steps.desc(), _kind()))]

    async def lately(self, hours: float) -> StoppedLately | None:
        """What stopped in the last `hours`. None if nothing did."""
        since = func.clock_timestamp() - func.make_interval(0, 0, 0, 0, 0, 0, hours * 3600)
        rows = (await self._s.execute(
            select(StageRun.doc_id, _kind(), StageRun.updated_at)
            .where(StageRun.updated_at >= since, is_stopped()))).all()
        if not rows:
            return None
        by_kind: dict[str, int] = {}
        for _, kind, _ in rows:
            by_kind[kind] = by_kind.get(kind, 0) + 1
        return StoppedLately(
            steps=len(rows), reports=len({doc_id for doc_id, _, _ in rows}),
            by_kind=dict(sorted(by_kind.items())), newest=max(at for _, _, at in rows))

    async def reports_of_kind(self, kind: str, limit: int) -> dict[str, str]:
        """The Reports with a step that stopped in this way, in the order of the list, each
        with one such step."""
        newest = func.max(StageRun.updated_at)
        rows = await self._s.execute(
            select(StageRun.doc_id, func.max(StageRun.id).label("step_id"))
            .where(is_stopped(), _kind() == kind)
            .group_by(StageRun.doc_id).order_by(newest.desc(), StageRun.doc_id).limit(limit))
        return {row.doc_id: row.step_id for row in rows}

    async def reports_of_steps(self, step_ids: Collection[str]) -> dict[str, str]:
        """The Report of each step, also of one that was retried since. Without those that are
        gone."""
        rows = await self._s.execute(
            select(StageRun.id, StageRun.doc_id).where(StageRun.id.in_(list(step_ids))))
        return {row.id: row.doc_id for row in rows}
