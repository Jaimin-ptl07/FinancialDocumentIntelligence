"""Persistence for Research sessions and what they hold (S8, migration 0024).

Ownership is part of every read that starts from an id an Invitee supplies: a
session, Finding, result or Research report another Invitee owns is
indistinguishable from one that does not exist. Every write is idempotent by
its natural key (`ON CONFLICT DO NOTHING`), so a resumed Agent run that saves
the same Finding, snapshot or result again saves it once.
"""

import uuid
from collections.abc import Mapping, Sequence

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.research.models import (
    AgentWriteRow,
    AnalyticsResultRow,
    ComparisonResultRow,
    EvidenceSnapshotRow,
    ResearchFindingRow,
    ResearchReportRow,
    ResearchSessionRow,
)


class ResearchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    # -- sessions --------------------------------------------------------------

    async def create(self, *, user_id: str, title: str, description: str = "",
                     company_id: str | None = None,
                     conversation_id: str | None = None) -> ResearchSessionRow:
        row = ResearchSessionRow(id=str(uuid.uuid4()), user_id=user_id, title=title,
                                 description=description, company_id=company_id,
                                 conversation_id=conversation_id, status="active")
        self._s.add(row)
        await self._s.flush()
        return row

    async def get_for_user(self, session_id: str, user_id: str) -> ResearchSessionRow | None:
        row: ResearchSessionRow | None = await self._s.scalar(
            select(ResearchSessionRow).where(ResearchSessionRow.id == session_id,
                                             ResearchSessionRow.user_id == user_id)
            .execution_options(populate_existing=True))
        return row

    async def get(self, session_id: str) -> ResearchSessionRow | None:
        row: ResearchSessionRow | None = await self._s.get(
            ResearchSessionRow, session_id, populate_existing=True)
        return row

    async def for_conversation(self, conversation_id: str) -> ResearchSessionRow | None:
        row: ResearchSessionRow | None = await self._s.scalar(
            select(ResearchSessionRow).where(
                ResearchSessionRow.conversation_id == conversation_id))
        return row

    async def list_for_user(self, user_id: str, *, company_id: str | None = None,
                            limit: int = 50) -> list[ResearchSessionRow]:
        stmt = select(ResearchSessionRow).where(ResearchSessionRow.user_id == user_id)
        if company_id is not None:
            stmt = stmt.where(ResearchSessionRow.company_id == company_id)
        rows = await self._s.scalars(
            stmt.order_by(ResearchSessionRow.updated_at.desc(), ResearchSessionRow.id)
            .limit(limit))
        return list(rows)

    async def update(self, session_id: str, user_id: str, **values: object) -> bool:
        res = await self._s.execute(
            update(ResearchSessionRow)
            .where(ResearchSessionRow.id == session_id, ResearchSessionRow.user_id == user_id)
            .values(**values, updated_at=func.now()))
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def touch(self, session_id: str) -> None:
        await self._s.execute(update(ResearchSessionRow)
                              .where(ResearchSessionRow.id == session_id)
                              .values(updated_at=func.now()))

    async def delete(self, session_id: str, user_id: str) -> bool:
        res = await self._s.execute(
            delete(ResearchSessionRow)
            .where(ResearchSessionRow.id == session_id, ResearchSessionRow.user_id == user_id))
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    # -- Findings ----------------------------------------------------------------

    async def add_finding(self, *, session_id: str, finding_key: str, run_id: str | None,
                          title: str, description: str, type_: str, status: str,
                          claims: Sequence[Mapping[str, object]], concepts: Sequence[str],
                          fiscal_years: Sequence[str],
                          evidence_ids: Sequence[str]) -> bool:
        """True when the Finding is new; False when (session, key) exists."""
        res = await self._s.execute(
            insert(ResearchFindingRow).values(
                id=str(uuid.uuid4()), session_id=session_id, finding_key=finding_key,
                run_id=run_id, title=title, description=description, type=type_,
                status=status, claims=[dict(c) for c in claims], concepts=list(concepts),
                fiscal_years=list(fiscal_years), evidence_ids=list(evidence_ids),
            ).on_conflict_do_nothing(constraint="uq_research_finding_key"))
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def findings(self, session_id: str) -> list[ResearchFindingRow]:
        rows = await self._s.scalars(
            select(ResearchFindingRow).where(ResearchFindingRow.session_id == session_id)
            .order_by(ResearchFindingRow.created_at, ResearchFindingRow.id))
        return list(rows)

    async def finding_for_user(self, finding_id: str, user_id: str
                               ) -> ResearchFindingRow | None:
        row: ResearchFindingRow | None = await self._s.scalar(
            select(ResearchFindingRow).join(
                ResearchSessionRow, ResearchSessionRow.id == ResearchFindingRow.session_id)
            .where(ResearchFindingRow.id == finding_id, ResearchSessionRow.user_id == user_id))
        return row

    # -- Evidence snapshots --------------------------------------------------------

    async def snapshotted(self, session_id: str, evidence_ids: Sequence[str]) -> set[str]:
        if not evidence_ids:
            return set()
        rows = await self._s.scalars(
            select(EvidenceSnapshotRow.evidence_id).where(
                EvidenceSnapshotRow.session_id == session_id,
                EvidenceSnapshotRow.evidence_id.in_(list(evidence_ids))))
        return set(rows)

    async def add_snapshot(self, *, session_id: str, evidence_id: str, kind: str,
                           doc_id: str | None, doc_key: str | None,
                           report_version: int | None, company_id: str | None,
                           fiscal_year: str | None, page: int | None, section: str | None,
                           basis: str | None, location: Mapping[str, object], content: str,
                           found: bool) -> None:
        await self._s.execute(
            insert(EvidenceSnapshotRow).values(
                id=str(uuid.uuid4()), session_id=session_id, evidence_id=evidence_id,
                kind=kind, doc_id=doc_id, doc_key=doc_key, report_version=report_version,
                company_id=company_id, fiscal_year=fiscal_year, page=page, section=section,
                basis=basis, location=dict(location), content=content, found=found,
            ).on_conflict_do_nothing(constraint="uq_evidence_snapshot"))

    async def snapshots(self, session_id: str) -> list[EvidenceSnapshotRow]:
        rows = await self._s.scalars(
            select(EvidenceSnapshotRow).where(EvidenceSnapshotRow.session_id == session_id)
            .order_by(EvidenceSnapshotRow.created_at, EvidenceSnapshotRow.evidence_id))
        return list(rows)

    # -- saved results ---------------------------------------------------------------

    async def add_analytics(self, **values: object) -> bool:
        res = await self._s.execute(
            insert(AnalyticsResultRow).values(id=str(uuid.uuid4()), **values)
            .on_conflict_do_nothing(constraint="uq_analytics_result_key"))
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def add_comparison(self, **values: object) -> bool:
        res = await self._s.execute(
            insert(ComparisonResultRow).values(id=str(uuid.uuid4()), **values)
            .on_conflict_do_nothing(constraint="uq_comparison_result_key"))
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def analytics(self, session_id: str) -> list[AnalyticsResultRow]:
        rows = await self._s.scalars(
            select(AnalyticsResultRow).where(AnalyticsResultRow.session_id == session_id)
            .order_by(AnalyticsResultRow.created_at, AnalyticsResultRow.id))
        return list(rows)

    async def comparisons(self, session_id: str) -> list[ComparisonResultRow]:
        rows = await self._s.scalars(
            select(ComparisonResultRow).where(ComparisonResultRow.session_id == session_id)
            .order_by(ComparisonResultRow.created_at, ComparisonResultRow.id))
        return list(rows)

    async def analytics_for_user(self, result_id: str, user_id: str
                                 ) -> AnalyticsResultRow | None:
        row: AnalyticsResultRow | None = await self._s.scalar(
            select(AnalyticsResultRow).join(
                ResearchSessionRow, ResearchSessionRow.id == AnalyticsResultRow.session_id)
            .where(AnalyticsResultRow.id == result_id, ResearchSessionRow.user_id == user_id))
        return row

    async def comparison_for_user(self, result_id: str, user_id: str
                                  ) -> ComparisonResultRow | None:
        row: ComparisonResultRow | None = await self._s.scalar(
            select(ComparisonResultRow).join(
                ResearchSessionRow, ResearchSessionRow.id == ComparisonResultRow.session_id)
            .where(ComparisonResultRow.id == result_id, ResearchSessionRow.user_id == user_id))
        return row

    # -- Research reports -------------------------------------------------------------

    async def create_report(self, *, session_id: str, user_id: str, kind: str, title: str,
                            instructions: str) -> ResearchReportRow:
        row = ResearchReportRow(id=str(uuid.uuid4()), session_id=session_id, user_id=user_id,
                                kind=kind, title=title, instructions=instructions,
                                status="generating", exports={})
        self._s.add(row)
        await self._s.flush()
        return row

    async def attach_run(self, report_id: str, run_id: str) -> None:
        await self._s.execute(update(ResearchReportRow).where(ResearchReportRow.id == report_id)
                              .values(run_id=run_id))

    async def report(self, report_id: str) -> ResearchReportRow | None:
        row: ResearchReportRow | None = await self._s.get(
            ResearchReportRow, report_id, populate_existing=True)
        return row

    async def report_for_user(self, report_id: str, user_id: str) -> ResearchReportRow | None:
        row: ResearchReportRow | None = await self._s.scalar(
            select(ResearchReportRow).where(ResearchReportRow.id == report_id,
                                            ResearchReportRow.user_id == user_id)
            .execution_options(populate_existing=True))
        return row

    async def report_for_run(self, run_id: str) -> ResearchReportRow | None:
        row: ResearchReportRow | None = await self._s.scalar(
            select(ResearchReportRow).where(ResearchReportRow.run_id == run_id))
        return row

    async def reports_for_user(self, user_id: str, *, session_id: str | None = None,
                               limit: int = 50) -> list[ResearchReportRow]:
        stmt = select(ResearchReportRow).where(ResearchReportRow.user_id == user_id)
        if session_id is not None:
            stmt = stmt.where(ResearchReportRow.session_id == session_id)
        rows = await self._s.scalars(
            stmt.order_by(ResearchReportRow.created_at.desc(), ResearchReportRow.id)
            .limit(limit))
        return list(rows)

    async def finish_report(self, report_id: str, *, status: str,
                            body: Mapping[str, object] | None = None,
                            exports: Mapping[str, str] | None = None,
                            title: str | None = None, error: str | None = None) -> None:
        values: dict[str, object] = {"status": status, "error": error}
        if body is not None:
            values["body"] = dict(body)
        if exports is not None:
            values["exports"] = dict(exports)
        if title is not None:
            values["title"] = title
        await self._s.execute(update(ResearchReportRow)
                              .where(ResearchReportRow.id == report_id).values(**values))

    # -- agents' idempotent writes -------------------------------------------------------

    async def write_for(self, run_id: str, write_key: str) -> AgentWriteRow | None:
        row: AgentWriteRow | None = await self._s.get(AgentWriteRow, (run_id, write_key))
        return row

    async def record_write(self, *, run_id: str, write_key: str, kind: str, target_id: str,
                           detail: Mapping[str, object] | None = None) -> bool:
        res = await self._s.execute(
            insert(AgentWriteRow).values(run_id=run_id, write_key=write_key, kind=kind,
                                         target_id=target_id, detail=dict(detail or {}))
            .on_conflict_do_nothing(constraint="pk_agent_write"))
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]
