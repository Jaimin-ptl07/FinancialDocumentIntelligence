"""Company registry persistence (ADR-0003). The caller owns the transaction --
commit is theirs, not ours.

The Report link and coverage UPDATEs run on documents' `document` rows, so they
go through documents' public repository (R10.1); the Report reads here are
Option-1 read joins on documents' models."""

import uuid
from collections.abc import Collection
from datetime import date, datetime
from typing import Final, TypedDict

import sqlalchemy
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit.models import AuditEventRow
from fdi.modules.companies.models import Company, CompanyChange, CompanyIdentifier, ReportLinkChange
from fdi.modules.documents import DocumentRepository, RegistryRepository
from fdi.modules.documents.models import Document
from fdi.modules.identity.models import AppUser

# `document.link_status` of a Report an Invitee has still to settle, and the
# `report_link_change` action that says one Report took another's place
# (ADR-0020). `services.reports` re-exports both: it sits above this file.
AWAITING_CONFIRMATION: Final = "awaiting_confirmation"
CHANGE_REPLACE: Final = "replace_report"


class CompanySummaryRow(TypedDict):
    """What the Companies list shows beside each Company (UX2, #83): how
    many Reports its history holds (each Fiscal year once, as
    `CompanyRepository.latest_documents` counts them), its newest Fiscal year,
    and when anything last happened to it."""

    report_count: int
    latest_fiscal_year: str | None
    last_activity_at: datetime


class CompanyRepository:
    """Company registry persistence (ADR-0003). The caller owns the
    transaction. `fdi.modules.companies.services.registry.CompanyRegistry` is the main
    caller; other modules reach it only through companies' public API (`get`,
    `lock_for_update`, `latest_documents`), never these tables."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get(self, company_id: str) -> Company | None:
        return await self._s.get(Company, company_id)

    async def lock_for_update(self, company_id: str) -> None:
        """Row-lock one Company until the caller's transaction ends (SELECT ...
        FOR UPDATE). Facts' projection serialises its re-derivations on it, and
        names no companies ORM class to do so (R10.1)."""
        await self._s.execute(
            select(Company.id).where(Company.id == company_id).with_for_update())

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

    async def lock_report(self, doc_id: str) -> None:
        """Lock one Report and then its row (documents' own methods, R10.1) -- before
        its Company, always. The first also orders this transaction against the
        Report's steps and the requests for them."""
        await RegistryRepository(self._s).lock_document(doc_id)
        await DocumentRepository(self._s).lock_for_update(doc_id)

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
        its link status and method. The UPDATE is documents' (R10.1):
        `DocumentRepository.set_report_link`, on this session."""
        return await DocumentRepository(self._s).set_report_link(
            doc_id, company_id=company_id, link_status=link_status,
            link_method=link_method, keep_method=keep_method,
        )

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
        """What the Report covers. The UPDATE is documents' (R10.1):
        `DocumentRepository.set_report_coverage`, on this session."""
        return await DocumentRepository(self._s).set_report_coverage(
            doc_id, fiscal_year=fiscal_year, period_start=period_start,
            period_end=period_end, report_type=report_type,
            fiscal_year_method=fiscal_year_method, keep_method=keep_method,
        )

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

    async def last_report_changes(
        self, doc_ids: Collection[str]
    ) -> dict[str, tuple[ReportLinkChange, str]]:
        """By Report: the last of its `report_changes`."""
        if not doc_ids:
            return {}
        rows = await self._s.execute(
            select(ReportLinkChange, AppUser.email)
            .join(AppUser, AppUser.id == ReportLinkChange.invitee_id)
            .where(ReportLinkChange.doc_id.in_(list(doc_ids)))
            .order_by(ReportLinkChange.at, ReportLinkChange.id))
        return {change.doc_id: (change, email) for change, email in rows.all()}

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
    def _history(
        company_id: str | None, *, without: str | None = None,
        among: Collection[str] | None = None,
    ) -> sqlalchemy.Subquery:
        """The ids (and Company) of the Reports a Company's history shows --
        of one Company, or of every Company at once when `company_id` is
        None. The rule is `latest_documents`'; this is its only statement.
        `without` leaves one Report out (what would stand if it were not
        there); `among` considers only those Reports."""
        group = func.coalesce(Document.doc_key, Document.id)
        awaiting = func.coalesce(Document.link_status, "") == AWAITING_CONFIRMATION
        # A Report an Invitee confirmed as the replacement counts from then,
        # not from its upload: it may be the older of the two files.
        replaced_at = (
            select(ReportLinkChange.doc_id, func.max(ReportLinkChange.at).label("at"))
            .where(ReportLinkChange.action == CHANGE_REPLACE)
            .group_by(ReportLinkChange.doc_id)
            .subquery()
        )
        newest = (
            Document.version.desc().nullslast(), Document.created_at.desc(), Document.id,
        )
        per_doc_key = (
            select(
                Document.id.label("id"),
                Document.company_id.label("company_id"),
                Document.fiscal_year.label("fiscal_year"),
                Document.report_type.label("report_type"),
                sqlalchemy.case(
                    (replaced_at.c.at > Document.created_at, replaced_at.c.at),
                    else_=Document.created_at,
                ).label("since"),
                awaiting.label("awaiting"),
                func.row_number()
                .over(partition_by=(Document.company_id, group), order_by=newest)
                .label("rn"),
                func.row_number()
                .over(partition_by=(Document.company_id, group, awaiting), order_by=newest)
                .label("rn_of_status"),
            )
            .outerjoin(replaced_at, replaced_at.c.doc_id == Document.id)
            .where(
                Document.company_id == company_id
                if company_id is not None else Document.company_id.is_not(None)
            )
        )
        if without is not None:
            per_doc_key = per_doc_key.where(Document.id != without)
        if among is not None:
            per_doc_key = per_doc_key.where(Document.id.in_(list(among)))
        ranked = per_doc_key.subquery()
        # The newest filed version of each `doc_key`, and beside it a newer
        # one still awaiting confirmation: that one supersedes nothing yet.
        latest = (
            select(ranked)
            .where(sqlalchemy.or_(
                sqlalchemy.and_(ranked.c.rn_of_status == 1, ~ranked.c.awaiting),
                sqlalchemy.and_(ranked.c.rn == 1, ranked.c.awaiting),
            ))
            .subquery()
        )
        # An undated or awaiting Report partitions on its own id, so it is
        # never merged with another.
        own_key = sqlalchemy.case(
            (sqlalchemy.or_(latest.c.fiscal_year.is_(None), latest.c.awaiting), latest.c.id),
            else_=None,
        )
        per_year = (
            select(
                latest.c.id.label("id"),
                latest.c.company_id.label("company_id"),
                func.row_number()
                .over(
                    partition_by=(
                        latest.c.company_id, latest.c.fiscal_year, latest.c.report_type,
                        own_key,
                    ),
                    order_by=(latest.c.since.desc(), latest.c.id),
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
           Report for the same year was filed under another `doc_key`, the
           newest stands for that year -- by upload, or by when an Invitee
           confirmed that it replaces the other -- and the older one drops out
           of the history. Nothing is re-keyed: every `doc_key` keeps its rows
           and versions and still scopes retrieval exactly as before. A
           Report with no Fiscal year is never merged with anything -- it is
           its own entry.

        A Report awaiting confirmation is listed beside the one it may
        replace and takes no part in either step (ADR-0020).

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
        # A Report awaiting confirmation shares its year with the one filed
        # there: the year still counts once.
        place = sqlalchemy.case(
            (Document.fiscal_year.is_(None), Document.id),
            else_=Document.fiscal_year + "/" + func.coalesce(Document.report_type, ""),
        )
        counts = (
            select(Document.company_id.label("company_id"),
                   func.count(sqlalchemy.distinct(place)).label("n"))
            .where(Document.id.in_(select(history.c.id)))
            .group_by(Document.company_id)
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
        self, company_id: str, *, fiscal_year: str, report_type: str,
        without: str | None = None,
    ) -> Document | None:
        """The Report that stands for this Fiscal year and type in the
        Company's history -- the one another Report for them would replace
        (ADR-0020). None while the year is open: a Report still awaiting
        confirmation does not hold it. `without`: as if that Report were not
        there."""
        history = self._history(company_id, without=without)
        stmt = (
            select(Document)
            .where(
                Document.id.in_(select(history.c.id)),
                Document.fiscal_year == fiscal_year,
                Document.report_type == report_type,
                Document.link_status.is_distinct_from(AWAITING_CONFIRMATION),
            )
            .limit(1)
            .execution_options(populate_existing=True)
        )
        found: Document | None = (await self._s.execute(stmt)).scalars().first()
        return found

    async def replaced_documents(self, company_id: str, *, among: Collection[str]) -> set[str]:
        """Which of `among` an Invitee's confirmation replaced: their Fiscal
        year and type is held by a Report (or a later version of one)
        confirmed as a replacement. Reports that share a year with no such
        confirmation -- filed before #183 -- are never named, so nothing
        changes under them. Judged among `among` only: a replacement still
        being read does not empty the year it will take."""
        if len(among) < 2:
            return set()
        history = self._history(company_id, among=among)
        group = func.coalesce(Document.doc_key, Document.id)
        rows = (await self._s.execute(
            select(Document.id, group, Document.fiscal_year, Document.report_type,
                   Document.id.in_(select(history.c.id)),
                   Document.id.in_(select(ReportLinkChange.doc_id).where(
                       ReportLinkChange.action == CHANGE_REPLACE)))
            .where(Document.id.in_(list(among)), Document.company_id == company_id)
        )).all()
        confirmed = {key for _, key, _, _, _, replaces in rows if replaces}
        held = {(fy, kind) for _, key, fy, kind, stands, _ in rows
                if stands and fy is not None and key in confirmed}
        return {doc_id for doc_id, _, fy, kind, stands, _ in rows
                if not stands and (fy, kind) in held}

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
