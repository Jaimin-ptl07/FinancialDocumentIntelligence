"""Eval and Company registry persistence. The caller owns the transaction —
commit is theirs, not ours. Documents' repositories (`RegistryRepository`,
`DocumentRepository`) live in `fdi.modules.documents.repositories`."""

import uuid
from datetime import date, datetime
from typing import TypedDict

import sqlalchemy
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.eval_types import EvalOutcome
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.documents.models import Document
from fdi.modules.identity.models import AppUser
from fdi.platform.db.models import (
    Company,
    CompanyChange,
    CompanyIdentifier,
    EvalCaseResult,
    EvalRun,
    ReportLinkChange,
)


class CompanySummaryRow(TypedDict):
    """What the Companies list shows beside each Company (UX2, #83): how
    many Reports its history holds (each Fiscal year once, as
    `CompanyRepository.latest_documents` counts them), its newest Fiscal year,
    and when anything last happened to it."""

    report_count: int
    latest_fiscal_year: str | None
    last_activity_at: datetime


class EvalRepository:
    """Eval run + case_result persistence. The caller owns the transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def record_run(
        self,
        run_id: str,
        candidate_name: str,
        candidate_version: int,
        dataset_name: str,
        dataset_version: int,
        metric_name: str,
        outcome: EvalOutcome,
    ) -> None:
        self._s.add(
            EvalRun(
                id=run_id,
                candidate_name=candidate_name,
                candidate_version=candidate_version,
                dataset_name=dataset_name,
                dataset_version=dataset_version,
                metric_name=metric_name,
                aggregate=outcome.aggregate,
            )
        )
        # Flush the parent row before the children: EvalCaseResult.eval_run_id is
        # a real FK, and with no ORM relationship() linking the two mapped
        # classes, the unit of work has no dependency edge to order these two
        # inserts itself — a single flush() at the end risked emitting the
        # child INSERT first and tripping the FK constraint (seen locally).
        await self._s.flush()
        for result in outcome.results:
            self._s.add(
                EvalCaseResult(
                    id=str(uuid.uuid4()),
                    eval_run_id=run_id,
                    case_id=result.case_id,
                    score=result.score,
                )
            )
        await self._s.flush()

    async def leaderboard(
        self, dataset_name: str, metric_name: str
    ) -> list[tuple[str, int, float]]:
        # SP-3 scale: datasets/candidates are small, so fetch every matching run
        # and reduce to "latest per candidate" in Python rather than a
        # window-function/subquery on max(created_at). Simpler to read and
        # correct; revisit with a DB-side query if this table grows large.
        rows = (
            await self._s.execute(
                sqlalchemy.select(EvalRun).where(
                    EvalRun.dataset_name == dataset_name,
                    EvalRun.metric_name == metric_name,
                )
            )
        ).scalars().all()

        latest: dict[str, EvalRun] = {}
        for run in rows:
            current = latest.get(run.candidate_name)
            if current is None or run.created_at > current.created_at:
                latest[run.candidate_name] = run

        ranked = sorted(latest.values(), key=lambda r: r.aggregate, reverse=True)
        return [(r.candidate_name, r.candidate_version, r.aggregate) for r in ranked]


class CompanyRepository:
    """Company registry persistence (ADR-0003). The caller owns the
    transaction. `fdi.modules.companies.services.registry.CompanyRegistry` is the only
    caller: everything else goes through it, never these tables."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get(self, company_id: str) -> Company | None:
        return await self._s.get(Company, company_id)

    async def get_by_cin(self, cin: str) -> Company | None:
        found: Company | None = (
            await self._s.execute(select(Company).where(Company.cin == cin))
        ).scalar_one_or_none()
        return found

    async def get_or_create_by_cin(self, *, cin: str, name: str) -> tuple[Company, bool]:
        """(the Company with this CIN, whether this call created it).

        `INSERT .. ON CONFLICT DO NOTHING` then a read, not read-then-insert:
        two uploads of the same new issuer resolving at once must end with ONE
        Company, and `uq_company_cin` is what decides the race -- the loser's
        insert is a no-op and its read finds the winner's row."""
        inserted = (
            await self._s.execute(
                pg_insert(Company)
                .values(id=str(uuid.uuid4()), cin=cin, name=name)
                .on_conflict_do_nothing(constraint="uq_company_cin")
                .returning(Company.id)
            )
        ).scalar_one_or_none()
        company = (
            await self._s.execute(select(Company).where(Company.cin == cin))
        ).scalar_one()
        return company, inserted is not None

    async def all(self) -> list[Company]:
        rows = (
            await self._s.execute(select(Company).order_by(Company.name, Company.id))
        ).scalars().all()
        return list(rows)

    # --- hand curation (S2.4) ------------------------------------------------

    async def create(
        self, *, cin: str, name: str, sector: str | None = None
    ) -> Company | None:
        """A new Company, or None when its CIN is already taken -- decided by
        `uq_company_cin`, not by a read first, so two Invitees creating the
        same Company at once still end with one."""
        inserted = (
            await self._s.execute(
                pg_insert(Company)
                .values(id=str(uuid.uuid4()), cin=cin, name=name, sector=sector)
                .on_conflict_do_nothing(constraint="uq_company_cin")
                .returning(Company.id)
            )
        ).scalar_one_or_none()
        if inserted is None:
            return None
        return await self._s.get(Company, inserted)

    async def update(
        self, company: Company, *, cin: str, name: str, sector: str | None
    ) -> bool:
        """Set the Company's CIN, name and sector; False (and nothing changed)
        when the CIN belongs to another Company. A savepoint keeps the
        caller's transaction usable after the constraint fires."""
        try:
            async with self._s.begin_nested():
                await self._s.execute(
                    sqlalchemy.update(Company)
                    .where(Company.id == company.id)
                    .values(cin=cin, name=name, sector=sector)
                )
        except IntegrityError:
            return False
        await self._s.refresh(company)
        return True

    async def add_identifier(
        self, company_id: str, *, kind: str, value: str, key: str
    ) -> CompanyIdentifier | None:
        """The new identifier, or None when (kind, key) is already held -- by
        this Company or another (`uq_company_identifier_kind_key`)."""
        inserted = (
            await self._s.execute(
                pg_insert(CompanyIdentifier)
                .values(
                    id=str(uuid.uuid4()), company_id=company_id, kind=kind, value=value, key=key
                )
                .on_conflict_do_nothing(constraint="uq_company_identifier_kind_key")
                .returning(CompanyIdentifier.id)
            )
        ).scalar_one_or_none()
        if inserted is None:
            return None
        return await self._s.get(CompanyIdentifier, inserted)

    async def remove_identifier(
        self, company_id: str, identifier_id: str
    ) -> CompanyIdentifier | None:
        """The removed identifier, or None when the Company has no such one."""
        row = await self._s.get(CompanyIdentifier, identifier_id)
        if row is None or row.company_id != company_id:
            return None
        await self._s.delete(row)
        await self._s.flush()
        return row

    async def identifiers(self, company_id: str | None = None) -> list[CompanyIdentifier]:
        """One Company's identifiers, or every Company's when `company_id` is
        None -- oldest first."""
        stmt = select(CompanyIdentifier).order_by(
            CompanyIdentifier.created_at, CompanyIdentifier.id
        )
        if company_id is not None:
            stmt = stmt.where(CompanyIdentifier.company_id == company_id)
        return list((await self._s.execute(stmt)).scalars().all())

    async def record_change(
        self, company_id: str, *, invitee_id: str, action: str, detail: dict[str, object]
    ) -> None:
        self._s.add(
            CompanyChange(
                id=str(uuid.uuid4()), company_id=company_id, invitee_id=invitee_id,
                action=action, detail=detail,
            )
        )
        await self._s.flush()

    async def changes(self, company_id: str) -> list[tuple[CompanyChange, str]]:
        """(change, the acting Invitee's email), oldest first."""
        rows = (
            await self._s.execute(
                select(CompanyChange, AppUser.email)
                .join(AppUser, AppUser.id == CompanyChange.invitee_id)
                .where(CompanyChange.company_id == company_id)
                .order_by(CompanyChange.at, CompanyChange.id)
            )
        ).all()
        return [(change, email) for change, email in rows]

    async def report(self, doc_id: str) -> Document | None:
        """The Report's current row -- re-read, never a stale identity-map
        copy, since its link may just have been rewritten."""
        return await self._s.get(Document, doc_id, populate_existing=True)

    async def set_report_link(
        self,
        doc_id: str,
        *,
        company_id: str | None,
        link_status: str,
        link_method: str | None,
        keep_method: str | None = None,
    ) -> bool:
        """File the Report under `company_id` (None: under no Company) with
        its link status and method. With `keep_method`, a Report whose link
        was made by that method is left as it is and False returned -- decided
        in the UPDATE itself, so a resolution racing an Invitee's confirm
        cannot overwrite it."""
        stmt = sqlalchemy.update(Document).where(Document.id == doc_id)
        if keep_method is not None:
            stmt = stmt.where(Document.link_method.is_distinct_from(keep_method))
        result = await self._s.execute(
            stmt.values(company_id=company_id, link_status=link_status, link_method=link_method)
            .execution_options(synchronize_session=False)
        )
        await self._s.flush()
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def set_report_coverage(
        self,
        doc_id: str,
        *,
        fiscal_year: str | None,
        period_start: date | None,
        period_end: date | None,
        report_type: str | None,
        fiscal_year_method: str | None,
        keep_method: str | None = None,
    ) -> bool:
        """What the Report covers: its Fiscal year and period, report type,
        and how the Fiscal year was set. `keep_method` as `set_report_link`'s,
        against `fiscal_year_method`."""
        stmt = sqlalchemy.update(Document).where(Document.id == doc_id)
        if keep_method is not None:
            stmt = stmt.where(Document.fiscal_year_method.is_distinct_from(keep_method))
        result = await self._s.execute(
            stmt.values(
                fiscal_year=fiscal_year,
                period_start=period_start,
                period_end=period_end,
                report_type=report_type,
                fiscal_year_method=fiscal_year_method,
            ).execution_options(synchronize_session=False)
        )
        await self._s.flush()
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def record_report_change(
        self, doc_id: str, *, invitee_id: str, action: str, detail: dict[str, object]
    ) -> None:
        self._s.add(
            ReportLinkChange(
                id=str(uuid.uuid4()), doc_id=doc_id, invitee_id=invitee_id,
                action=action, detail=detail,
            )
        )
        await self._s.flush()

    async def report_changes(self, doc_id: str) -> list[tuple[ReportLinkChange, str]]:
        """(change, the acting Invitee's email), oldest first."""
        rows = (
            await self._s.execute(
                select(ReportLinkChange, AppUser.email)
                .join(AppUser, AppUser.id == ReportLinkChange.invitee_id)
                .where(ReportLinkChange.doc_id == doc_id)
                .order_by(ReportLinkChange.at, ReportLinkChange.id)
            )
        ).all()
        return [(change, email) for change, email in rows]

    async def reports_by_link_status(self, link_status: str) -> list[Document]:
        """Every Report with this link status, newest upload first."""
        rows = (
            await self._s.execute(
                select(Document)
                .where(Document.link_status == link_status)
                .order_by(Document.created_at.desc(), Document.id)
            )
        ).scalars().all()
        return list(rows)

    @staticmethod
    def _history(company_id: str | None) -> sqlalchemy.Subquery:
        """The ids (and Company) of the Reports a Company's history shows --
        of one Company, or of every Company at once when `company_id` is
        None. The rule is `latest_documents`'; this is its only statement."""
        group = func.coalesce(Document.doc_key, Document.id)
        per_doc_key = (
            select(
                Document.id.label("id"),
                Document.company_id.label("company_id"),
                Document.fiscal_year.label("fiscal_year"),
                Document.report_type.label("report_type"),
                Document.created_at.label("created_at"),
                func.row_number()
                .over(
                    partition_by=(Document.company_id, group),
                    order_by=(
                        Document.version.desc().nullslast(),
                        Document.created_at.desc(),
                        Document.id,
                    ),
                )
                .label("rn"),
            )
            .where(
                Document.company_id == company_id
                if company_id is not None else Document.company_id.is_not(None)
            )
            .subquery()
        )
        latest = select(per_doc_key).where(per_doc_key.c.rn == 1).subquery()
        # An undated Report partitions on its own id, so it is never merged.
        undated_own_key = sqlalchemy.case(
            (latest.c.fiscal_year.is_(None), latest.c.id), else_=None
        )
        per_year = (
            select(
                latest.c.id.label("id"),
                latest.c.company_id.label("company_id"),
                func.row_number()
                .over(
                    partition_by=(
                        latest.c.company_id, latest.c.fiscal_year, latest.c.report_type,
                        undated_own_key,
                    ),
                    order_by=(latest.c.created_at.desc(), latest.c.id),
                )
                .label("rn"),
            )
            .subquery()
        )
        return (
            select(per_year.c.id, per_year.c.company_id).where(per_year.c.rn == 1).subquery()
        )

    async def latest_documents(self, company_id: str) -> list[Document]:
        """The Company's Reports -- its history, each Fiscal year once (S2.6).

        1. One row per `doc_key`: its highest version filed under this
           Company. A corrected re-upload under the same `doc_key` is a new
           version of the same Report, not a second Report. Ranked as
           `list_latest_per_doc_key`.
        2. Then one row per (Fiscal year, report type): when the same issuer's
           Report for the same year was uploaded under another `doc_key`, the
           newest upload stands for that year and the older one drops out of
           the history. Nothing is re-keyed: every `doc_key` keeps its rows
           and versions and still scopes retrieval exactly as before. A
           Report with no Fiscal year is never merged with anything -- it is
           its own entry.

        THE one ordering of a Company's Reports: newest Fiscal year first (by
        period end), a Report with no Fiscal year yet after every dated one,
        then newest upload first."""
        history = self._history(company_id)
        rows = (
            await self._s.execute(
                select(Document)
                .where(Document.id.in_(select(history.c.id)))
                .order_by(
                    Document.period_end.desc().nullslast(),
                    Document.created_at.desc(),
                    Document.id,
                )
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
        return list(rows)

    async def summaries(self) -> dict[str, CompanySummaryRow]:
        """Every Company's list summary in one statement -- never a query per
        Company: its history's Report count and newest Fiscal year, and its
        last activity, the latest of its creation, a Report uploaded under it
        and an Audit event naming it."""
        history = self._history(None)
        counts = (
            select(history.c.company_id.label("company_id"), func.count().label("n"))
            .group_by(history.c.company_id)
            .subquery()
        )
        newest = (
            select(Document.company_id.label("company_id"), Document.fiscal_year)
            .where(Document.id.in_(select(history.c.id)), Document.fiscal_year.is_not(None))
            .order_by(
                Document.company_id, Document.period_end.desc().nullslast(),
                Document.created_at.desc(),
            )
            .distinct(Document.company_id)
            .subquery()
        )
        uploads = (
            select(Document.company_id.label("company_id"),
                   func.max(Document.created_at).label("at"))
            .where(Document.company_id.is_not(None))
            .group_by(Document.company_id)
            .subquery()
        )
        events = (
            select(AuditEventRow.company_id.label("company_id"),
                   func.max(AuditEventRow.occurred_at).label("at"))
            .where(AuditEventRow.company_id.is_not(None))
            .group_by(AuditEventRow.company_id)
            .subquery()
        )
        stmt = (
            select(
                Company.id,
                func.coalesce(counts.c.n, 0),
                newest.c.fiscal_year,
                # GREATEST ignores NULLs: a Company with no Report and no
                # event was last active when it was created.
                func.greatest(Company.created_at, uploads.c.at, events.c.at),
            )
            .outerjoin(counts, counts.c.company_id == Company.id)
            .outerjoin(newest, newest.c.company_id == Company.id)
            .outerjoin(uploads, uploads.c.company_id == Company.id)
            .outerjoin(events, events.c.company_id == Company.id)
        )
        return {
            company_id: CompanySummaryRow(
                report_count=int(n), latest_fiscal_year=fy, last_activity_at=at
            )
            for company_id, n, fy, at in (await self._s.execute(stmt)).all()
        }

    async def current_report(
        self, company_id: str, *, fiscal_year: str, report_type: str
    ) -> Document | None:
        """The Report that stands for this Fiscal year and type in the
        Company's history -- what an upload for the same year and type
        becomes the next version of (S2.6). None while the year is open."""
        history = self._history(company_id)
        stmt = (
            select(Document)
            .where(
                Document.id.in_(select(history.c.id)),
                Document.fiscal_year == fiscal_year,
                Document.report_type == report_type,
            )
            .order_by(Document.created_at.desc(), Document.id)
            .limit(1)
        )
        found: Document | None = (await self._s.execute(stmt)).scalars().first()
        return found

    async def asserted_by(self, doc_id: str) -> str | None:
        """The Invitee who uploaded the Report into a Company (its latest
        `assert_company` change), if one did."""
        value: str | None = await self._s.scalar(
            select(ReportLinkChange.invitee_id)
            .where(ReportLinkChange.doc_id == doc_id,
                   ReportLinkChange.action == "assert_company")
            .order_by(ReportLinkChange.at.desc(), ReportLinkChange.id.desc())
            .limit(1)
        )
        return value
