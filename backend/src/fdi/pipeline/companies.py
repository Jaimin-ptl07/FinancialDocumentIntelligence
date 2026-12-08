"""The company registry: the one interface to Companies and the Reports filed
under them (ADR-0003).

The worker (after the issuer stage), the backfill and the API all call
`CompanyRegistry`; none of them touch the company tables. Identification
itself is `fdi.core.issuer` (pure) materialised by the issuer stage; this
module only acts on its verdict:

* a confident CIN that is already known -> file the Report under it;
* a confident CIN that is new -> create the Company, then file the Report;
* anything else (no CIN, no clear winner, no issuer artifact) -> leave the
  Report under NO Company and say why. A Company is never created on a
  guess, nor from a name alone (design §6.1).

Resolving also records the Report's metadata from the same artifact (S2.2):
its Fiscal year and period, report type, link status and link method (`cin`).
`linked` means filed on a confident CIN (or by an Invitee);
`awaiting_confirmation` means the Report prints something about its issuer --
CINs with no clear winner, or company names but no CIN -- and waits, with
those candidates and the reason, for an Invitee; `unidentified` means it
prints neither. Neither of the last two is ever under a Company unless an
Invitee put it there. Statement bases are never stored: `company_reports`
reads them from the basis segmentation each time ("bases present").

An Invitee may also upload a Report INTO a Company (UX2, #83:
`assert_upload`): the Report is filed under it at once, link method
`asserted_by_invitee`. Resolving it later checks that word against the CIN
the Report prints: the same CIN confirms it (method `cin`); no confident CIN
leaves the Invitee's word standing; a different CIN puts the Report into
awaiting confirmation under the Company it was uploaded to -- never silently
re-filed -- with a `cin_mismatch` change and a `report.link_disputed` Audit
event.

An Invitee confirms or corrects a Report's Company (`link_report`) and
Fiscal year (`correct_fiscal_year`) here too (S2.3). Either is marked
`confirmed_by_invitee` and logged with who and when (append-only), and
resolving the Report again -- re-processing, backfill -- never overwrites it.

A pipeline-layer service, the same shape as `fdi.pipeline.crossdoc`:
pipeline -> platform -> core.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.core.company_names import (
    IDENTIFIER_KINDS,
    identifier_key,
    is_same_name,
    matches_initialism,
    matches_query,
    normalize_cin,
    normalize_identifier,
)
from fdi.core.issuer import fiscal_year_period
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.documents.domain.basis import bases_present
from fdi.modules.documents.pipeline.registry import REGISTRY
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import run_stage
from fdi.modules.documents.services.artifacts import read_artifact
from fdi.modules.documents.stages.basis import BasisStage
from fdi.pipeline.stages.issuer import ISSUER_STAGE, IssuerStage
from fdi.platform.db.models import (
    Company,
    CompanyChange,
    CompanyIdentifier,
    Document,
    ReportLinkChange,
    StageStatus,
)
from fdi.platform.db.repository import CompanyRepository, RegistryRepository

REPORT_TYPE_ANNUAL = "annual_report"
# The report types an Invitee may upload as (UX2, #83). One for now: FDI
# reads annual reports; a new type is added here and nowhere else.
REPORT_TYPES: tuple[str, ...] = (REPORT_TYPE_ANNUAL,)

LINKED = "linked"
AWAITING_CONFIRMATION = "awaiting_confirmation"
UNIDENTIFIED = "unidentified"
LINK_METHOD_CIN = "cin"
# An Invitee confirmed or corrected it (S2.3). Used for both the Company link
# (`link_method`) and the Fiscal year (`fiscal_year_method`); re-resolving a
# Report never overwrites what an Invitee set.
LINK_METHOD_INVITEE = "confirmed_by_invitee"
# Uploaded into a Company by an Invitee (UX2, #83): filed there at once, and
# checked against the CIN the Report prints once the issuer stage has run.
LINK_METHOD_ASSERTED = "asserted_by_invitee"
# The report_link_change actions an upload into a Company writes.
CHANGE_ASSERT = "assert_company"
CHANGE_CIN_MISMATCH = "cin_mismatch"

# The stage whose completion makes a Report searchable by /ask.
_RESEARCH_READY_STAGE = "index"


@dataclass(frozen=True)
class CinCandidate:
    """A CIN printed in the Report, with the company name printed beside it
    and the page."""

    cin: str
    name: str | None
    page: int | None


@dataclass(frozen=True)
class LinkCandidates:
    """What an Invitee chooses between for a Report awaiting confirmation:
    the CINs it prints, the company names it prints, and the Companies
    already in the registry that one of those CINs or names belongs to."""

    cins: "tuple[CinCandidate, ...]" = ()
    names: tuple[str, ...] = ()
    companies: "tuple[CompanyView, ...]" = ()


@dataclass(frozen=True)
class ReportLink:
    """What resolving one Report did. `company_id` is None when the Report
    was left unfiled; `reason` says why either way. `link_status` is None only
    when the issuer stage has not run. `candidates` are set while the Report
    awaits confirmation."""

    doc_id: str
    company_id: str | None
    cin: str | None
    created_company: bool
    reason: str
    link_status: str | None = None
    fiscal_year: str | None = None
    candidates: LinkCandidates | None = None


# --- hand curation and finding a Company (S2.4) ------------------------------


class CompanyCurationError(Exception):
    """A manual change the registry refused; the message says why."""


class InvalidCompanyInput(CompanyCurationError):
    """A malformed CIN, name or identifier."""


class CompanyConflict(CompanyCurationError):
    """The CIN or (type, value) identifier already belongs to a Company."""


class UnknownCompany(CompanyCurationError):
    """A Report cannot be filed under a Company that does not exist."""


@dataclass(frozen=True)
class IdentifierView:
    id: str
    kind: str
    value: str


@dataclass(frozen=True)
class ChangeView:
    """One manual change: what, by which Invitee, when."""

    action: str
    invitee_id: str
    invitee_email: str
    at: datetime
    detail: dict[str, object]


@dataclass(frozen=True)
class CompanyResolution:
    """What a Company name or alias resolves to. `company` is set only when
    exactly one Company carries that name, alias, identifier or CIN; its
    Reports are then listed as `CompanyRegistry.company_reports` lists them
    (by Fiscal year). Otherwise `company` is None and `candidates` are the
    Companies the caller must choose between (every exact match, or, with
    none, what a search finds)."""

    query: str
    company: "CompanyView | None"
    reports: "list[ReportView]" = field(default_factory=list)
    candidates: "list[CompanyView]" = field(default_factory=list)


def _identifier_view(row: CompanyIdentifier) -> IdentifierView:
    return IdentifierView(id=row.id, kind=row.kind, value=row.value)


def _change_view(change: CompanyChange, email: str) -> ChangeView:
    return ChangeView(
        action=change.action, invitee_id=change.invitee_id, invitee_email=email,
        at=change.at, detail=dict(change.detail),
    )


def _report_change_view(change: ReportLinkChange, email: str) -> ChangeView:
    return ChangeView(
        action=change.action, invitee_id=change.invitee_id, invitee_email=email,
        at=change.at, detail=dict(change.detail),
    )


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned:
        raise InvalidCompanyInput("a Company needs a name")
    return cleaned


def _clean_cin(cin: str) -> str:
    canonical = normalize_cin(cin)
    if canonical is None:
        raise InvalidCompanyInput(f"{cin!r} is not a 21-character CIN")
    return canonical


@dataclass(frozen=True)
class CompanyView:
    id: str
    cin: str
    name: str
    sector: str | None = None


@dataclass(frozen=True)
class CompanySummary:
    """A Company as the Companies list shows it (UX2, #83)."""

    company: CompanyView
    report_count: int
    latest_fiscal_year: str | None
    last_activity_at: datetime | None


@dataclass(frozen=True)
class ReportView:
    """A Report as an Invitee sees it: what it covers, how it was filed, which
    statement bases it contains (read from the basis segmentation, never
    stored) and whether it is ready to research (`processing_status`:
    "ready" once searchable, else "failed" if a stage failed, else
    "processing")."""

    doc_id: str
    doc_key: str | None
    version: int | None
    filename: str | None
    fiscal_year: str | None
    # How sure the issuer stage is of `fiscal_year` ("high", "low" when the
    # Report contradicts itself, "none" when no year is printed) and why --
    # read from the issuer artifact, so an open Fiscal year is explained.
    fiscal_year_confidence: str | None
    fiscal_year_reason: str | None
    period_start: date | None
    period_end: date | None
    report_type: str | None
    link_status: str | None
    link_method: str | None
    bases_present: tuple[str, ...]
    processing_status: str
    # S2.3: the Company it is filed under (None while awaiting confirmation
    # or unidentified, unless an Invitee filed it), why the issuer stage
    # could or could not file it, and -- only while awaiting confirmation --
    # what an Invitee chooses between.
    company_id: str | None = None
    link_reason: str | None = None
    candidates: LinkCandidates | None = None
    # How the Fiscal year was set: None (the issuer stage) or
    # "confirmed_by_invitee"; and the latest manual change, who and when.
    fiscal_year_method: str | None = None
    last_change: "ChangeView | None" = None
    # S9: how many pages the Report has, as OCR billed them (None before OCR).
    page_count: int | None = None
    # UX2 (#83): when it was uploaded, and how far ingestion has got -- the
    # stages done out of every registered stage, and the first failed one.
    uploaded_at: datetime | None = None
    stages_done: int = 0
    stages_total: int = 0
    failed_stage: str | None = None


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _company_view(company: Company) -> CompanyView:
    return CompanyView(id=company.id, cin=company.cin, name=company.name, sector=company.sector)


def _clean_sector(sector: str | None) -> str | None:
    cleaned = " ".join(sector.split()) if sector is not None else ""
    return cleaned or None


class _Unset:
    """`update_company`'s "leave the sector as it is" (None clears it)."""


UNSET = _Unset()


def processing_status(latest_run_status: Mapping[str, str]) -> str:
    """A Report's readiness from the status of its latest run per stage: ready
    to research once it is searchable; otherwise failed if any stage failed;
    otherwise still processing."""
    if latest_run_status.get(_RESEARCH_READY_STAGE) == StageStatus.DONE:
        return "ready"
    if StageStatus.FAILED in latest_run_status.values():
        return "failed"
    return "processing"


def _iso_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _link_status(issuer: Mapping[str, object]) -> str:
    """Linked only on a confident CIN. Anything the Report does print about
    its issuer -- CINs with no clear winner, or company names with no CIN --
    awaits an Invitee; a Report printing neither is unidentified."""
    if isinstance(issuer.get("cin"), str) and isinstance(issuer.get("issuer_name"), str):
        return LINKED
    if issuer.get("cin_candidates") or issuer.get("name_candidates"):
        return AWAITING_CONFIRMATION
    return UNIDENTIFIED


def _mappings(value: object) -> list[Mapping[str, object]]:
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, list) else []


def _cin_candidates(issuer: Mapping[str, object]) -> tuple[CinCandidate, ...]:
    out: list[CinCandidate] = []
    for c in _mappings(issuer.get("cin_candidates")):
        cin = c.get("cin")
        if not isinstance(cin, str):
            continue
        evidence = c.get("evidence")
        page = evidence.get("page") if isinstance(evidence, Mapping) else None
        out.append(
            CinCandidate(
                cin=cin, name=_str_or_none(c.get("name")),
                page=page if isinstance(page, int) and not isinstance(page, bool) else None,
            )
        )
    return tuple(out)


def _name_candidates(issuer: Mapping[str, object]) -> tuple[str, ...]:
    names = (_str_or_none(n.get("name")) for n in _mappings(issuer.get("name_candidates")))
    return tuple(n for n in names if n is not None)


class CompanyRegistry:
    """The caller owns the transaction: `resolve_report` flushes, the caller
    commits."""

    def __init__(self, session: AsyncSession, store: ArtifactStore) -> None:
        self._s = session
        self._store = store
        self._companies = CompanyRepository(session)

    async def resolve_report(self, doc_id: str) -> ReportLink:
        """File one Report under its Company from its issuer artifact.
        Idempotent: resolving an already-filed Report files it again under
        the same Company."""
        issuer = await read_artifact(RegistryRepository(self._s), self._store, doc_id, ISSUER_STAGE)
        if issuer is None:
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason="the issuer stage has not run",
            )
        link_status = _link_status(issuer)
        before = await self._companies.report(doc_id)
        if before is None:
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason="there is no such Report",
            )
        # What an Invitee set is theirs: the writes below skip a Fiscal year
        # or a link made `confirmed_by_invitee`, in the UPDATE itself, so a
        # resolution racing an Invitee's confirm cannot undo it either.
        await self._companies.set_report_coverage(
            doc_id,
            fiscal_year=_str_or_none(issuer.get("fiscal_year")),
            period_start=_iso_date(issuer.get("period_start")),
            period_end=_iso_date(issuer.get("period_end")),
            report_type=before.report_type or REPORT_TYPE_ANNUAL,
            fiscal_year_method=None,
            keep_method=LINK_METHOD_INVITEE,
        )
        doc = await self._companies.report(doc_id)
        if doc is None:
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason="there is no such Report",
            )
        fiscal_year = doc.fiscal_year
        if doc.link_method == LINK_METHOD_INVITEE:
            return self._kept(doc)
        if doc.link_method == LINK_METHOD_ASSERTED and doc.company_id is not None:
            return await self._check_assertion(doc, issuer)
        reason = str(issuer.get("reason", ""))
        cin = issuer.get("cin")
        name = issuer.get("issuer_name")
        if not isinstance(cin, str) or not isinstance(name, str):
            # No confident issuer: filed under no Company, whatever an
            # earlier resolution filed it under.
            if not await self._companies.set_report_link(
                doc_id, company_id=None, link_status=link_status, link_method=None,
                keep_method=LINK_METHOD_INVITEE,
            ):
                return await self._kept_now(doc_id)
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason=reason, link_status=link_status, fiscal_year=fiscal_year,
                candidates=(
                    await self._candidates(issuer)
                    if link_status == AWAITING_CONFIRMATION else None
                ),
            )
        company, created = await self._companies.get_or_create_by_cin(cin=cin, name=name)
        if not await self._companies.set_report_link(
            doc_id, company_id=company.id, link_status=LINKED, link_method=LINK_METHOD_CIN,
            keep_method=LINK_METHOD_INVITEE,
        ):
            return await self._kept_now(doc_id)
        return ReportLink(
            doc_id=doc_id, company_id=company.id, cin=cin, created_company=created,
            reason=reason, link_status=link_status, fiscal_year=fiscal_year,
        )

    async def _check_assertion(
        self, doc: Document, issuer: Mapping[str, object]
    ) -> ReportLink:
        """Check the Company an Invitee uploaded the Report into against the
        CIN it prints (UX2, #83). Never re-files it on its own."""
        asserted = await self._companies.get(doc.company_id) if doc.company_id else None
        if asserted is None:  # the FK makes this unreachable; be explicit anyway
            return self._kept(doc)
        cin = issuer.get("cin")
        name = issuer.get("issuer_name")
        if not isinstance(cin, str) or not isinstance(name, str):
            # Nothing confident printed to contradict the Invitee: their word
            # stands (and a dispute an earlier reading raised is cleared).
            if not await self._companies.set_report_link(
                doc.id, company_id=asserted.id, link_status=LINKED,
                link_method=LINK_METHOD_ASSERTED, keep_method=LINK_METHOD_INVITEE,
            ):
                return await self._kept_now(doc.id)
            return ReportLink(
                doc_id=doc.id, company_id=asserted.id, cin=None, created_company=False,
                reason=("uploaded into this Company by an Invitee; the Report prints no "
                        "CIN that says otherwise"),
                link_status=LINKED, fiscal_year=doc.fiscal_year,
            )
        if cin == asserted.cin:
            # The printed CIN confirms the Invitee's word: filed as by CIN.
            if not await self._companies.set_report_link(
                doc.id, company_id=asserted.id, link_status=LINKED,
                link_method=LINK_METHOD_CIN, keep_method=LINK_METHOD_INVITEE,
            ):
                return await self._kept_now(doc.id)
            return ReportLink(
                doc_id=doc.id, company_id=asserted.id, cin=cin, created_company=False,
                reason=str(issuer.get("reason", "")), link_status=LINKED,
                fiscal_year=doc.fiscal_year,
            )
        # The Report prints another issuer's CIN: it waits, under the Company
        # it was uploaded into, for an Invitee to confirm or correct it.
        was_disputed = doc.link_status == AWAITING_CONFIRMATION
        if not await self._companies.set_report_link(
            doc.id, company_id=asserted.id, link_status=AWAITING_CONFIRMATION,
            link_method=LINK_METHOD_ASSERTED, keep_method=LINK_METHOD_INVITEE,
        ):
            return await self._kept_now(doc.id)
        other = await self._companies.get_by_cin(cin)
        reason = _disagreement(asserted, cin, other)
        if not was_disputed:
            # Recorded once, when the dispute arises -- not on every re-read.
            detail: dict[str, object] = {
                "company_id": asserted.id, "printed_cin": cin,
                "printed_company_id": other.id if other is not None else None,
            }
            invitee = await self._companies.asserted_by(doc.id)
            if invitee is not None:
                await self._companies.record_report_change(
                    doc.id, invitee_id=invitee, action=CHANGE_CIN_MISMATCH, detail=detail
                )
            record_audit(
                self._s, action="report.link_disputed", path=AuditPath.FILINGS,
                subject_type="report", subject_id=doc.id, company_id=asserted.id,
                user_id=None, actor_kind=ActorKind.SYSTEM,
                summary=f"Report {doc.filename or doc.id} awaits confirmation: {reason}",
                details=detail,
            )
        return ReportLink(
            doc_id=doc.id, company_id=asserted.id, cin=cin, created_company=False,
            reason=reason, link_status=AWAITING_CONFIRMATION, fiscal_year=doc.fiscal_year,
            candidates=await self._candidates(issuer, asserted=asserted),
        )

    @staticmethod
    def _kept(doc: Document) -> ReportLink:
        return ReportLink(
            doc_id=doc.id, company_id=doc.company_id, cin=None, created_company=False,
            reason="filed by an Invitee; resolving the Report again leaves it there",
            link_status=doc.link_status, fiscal_year=doc.fiscal_year,
        )

    async def _kept_now(self, doc_id: str) -> ReportLink:
        """The link write was skipped: an Invitee filed the Report while this
        resolution ran (or the Report has since gone)."""
        doc = await self._companies.report(doc_id)
        if doc is None:
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason="there is no such Report",
            )
        return self._kept(doc)

    async def _candidates(
        self, issuer: Mapping[str, object], *, asserted: Company | None = None
    ) -> LinkCandidates:
        """The Report's printed CINs and names, and the registry's Companies
        that one of them belongs to -- by CIN, or by name or alias, spelling
        aside. Suggestions only: nothing here files the Report. For a Report
        uploaded into a Company whose CIN it contradicts, the confident CIN
        it prints is a candidate too, and that Company comes first."""
        cins = _cin_candidates(issuer)
        printed = issuer.get("cin")
        if isinstance(printed, str) and all(c.cin != printed for c in cins):
            cins = (CinCandidate(cin=printed, name=_str_or_none(issuer.get("issuer_name")),
                                 page=None), *cins)
        names = _name_candidates(issuer)
        printed_cins = {c.cin for c in cins}
        printed_names = [*names, *(c.name for c in cins if c.name is not None)]
        companies = tuple(
            _company_view(company)
            for company, known_as in await self._names()
            if company.cin in printed_cins
            or any(is_same_name(p, k) for p in printed_names for k in known_as)
        )
        if asserted is not None:
            companies = (
                _company_view(asserted), *(c for c in companies if c.id != asserted.id)
            )
        return LinkCandidates(cins=cins, names=names, companies=companies)

    async def report(self, doc_id: str) -> ReportView | None:
        """One Report as an Invitee sees it; None when there is no such
        Report."""
        doc = await self._companies.report(doc_id)
        return await self._report_view(doc) if doc is not None else None

    async def reports_awaiting_confirmation(self) -> list[ReportView]:
        """Every Report waiting for an Invitee, newest upload first."""
        return [
            await self._report_view(d)
            for d in await self._companies.reports_by_link_status(AWAITING_CONFIRMATION)
        ]

    # --- an Invitee confirms or corrects a Report (S2.3) --------------------

    async def link_report(
        self, doc_id: str, *, company_id: str, invitee_id: str
    ) -> ReportView | None:
        """File a Report under `company_id` by an Invitee's word: confirming
        it (it was under no Company, or already under this one) or correcting
        it (it was under another). Its link method becomes
        `confirmed_by_invitee`, which re-resolving the Report never
        overwrites. None when there is no such Report; raises
        `UnknownCompany` when there is no such Company."""
        doc = await self._companies.report(doc_id)
        if doc is None:
            return None
        if await self._companies.get(company_id) is None:
            raise UnknownCompany(f"no Company {company_id}")
        previous = doc.company_id
        await self._companies.set_report_link(
            doc_id, company_id=company_id, link_status=LINKED, link_method=LINK_METHOD_INVITEE
        )
        detail: dict[str, object]
        if previous is None or previous == company_id:
            action, detail = "confirm", {"company_id": company_id}
        else:
            action, detail = "correct_company", {"company_id": [previous, company_id]}
        await self._companies.record_report_change(
            doc_id, invitee_id=invitee_id, action=action, detail=detail
        )
        return await self.report(doc_id)

    async def correct_fiscal_year(
        self, doc_id: str, *, fiscal_year: str, invitee_id: str
    ) -> ReportView | None:
        """Set a Report's Fiscal year by an Invitee's word ("FY2024-25"): its
        period follows (April 2024 - March 2025), so does its place in its
        Company's history, and re-resolving the Report never overwrites it.
        None when there is no such Report; raises `InvalidCompanyInput` for a
        label that is not one Fiscal year."""
        period = fiscal_year_period(fiscal_year)
        if period is None:
            raise InvalidCompanyInput(f"{fiscal_year!r} is not a Fiscal year like FY2024-25")
        doc = await self._companies.report(doc_id)
        if doc is None:
            return None
        label, start, end = period
        previous = doc.fiscal_year
        await self._companies.set_report_coverage(
            doc_id, fiscal_year=label, period_start=start, period_end=end,
            report_type=doc.report_type or REPORT_TYPE_ANNUAL,
            fiscal_year_method=LINK_METHOD_INVITEE,
        )
        await self._companies.record_report_change(
            doc_id, invitee_id=invitee_id, action="correct_fiscal_year",
            detail={"fiscal_year": [previous, label]},
        )
        return await self.report(doc_id)

    async def report_changes(self, doc_id: str) -> list[ChangeView]:
        """Every manual change to the Report's link, oldest first."""
        return [
            _report_change_view(c, email)
            for c, email in await self._companies.report_changes(doc_id)
        ]

    # --- hand curation (S2.4): every change records the acting Invitee -----

    async def create_company(
        self, *, name: str, cin: str, invitee_id: str, sector: str | None = None,
        aliases: tuple[str, ...] = (),
    ) -> CompanyView:
        """A Company entered by hand, ready for its Reports: one later
        ingested that prints this CIN is filed under it, not under a new
        Company. Its aliases (UX2) are added as identifiers in the same
        transaction. Raises `CompanyConflict` when the CIN or an alias is
        taken -- the caller then rolls the whole Company back."""
        clean_name, clean_cin = _clean_name(name), _clean_cin(cin)
        clean_sector = _clean_sector(sector)
        # Validate every alias before writing anything.
        keyed: dict[str, str] = {}
        for alias in aliases:
            canonical, key = (normalize_identifier("alias", alias),
                              identifier_key("alias", alias))
            if canonical is None or key is None:
                raise InvalidCompanyInput(f"{alias!r} is not a valid alias")
            keyed.setdefault(key, canonical)
        company = await self._companies.create(
            cin=clean_cin, name=clean_name, sector=clean_sector
        )
        if company is None:
            raise CompanyConflict(f"a Company with CIN {clean_cin} already exists")
        detail: dict[str, object] = {"name": clean_name, "cin": clean_cin}
        if clean_sector is not None:
            detail["sector"] = clean_sector
        await self._companies.record_change(
            company.id, invitee_id=invitee_id, action="create", detail=detail,
        )
        for key, canonical in keyed.items():
            row = await self._companies.add_identifier(
                company.id, kind="alias", value=canonical, key=key
            )
            if row is None:
                raise CompanyConflict(f"the alias {canonical!r} already belongs to a Company")
            await self._companies.record_change(
                company.id, invitee_id=invitee_id, action="add_identifier",
                detail={"type": "alias", "value": canonical},
            )
        return _company_view(company)

    async def update_company(
        self, company_id: str, *, invitee_id: str, name: str | None = None,
        cin: str | None = None, sector: str | None | _Unset = UNSET,
    ) -> CompanyView | None:
        """Rename a Company, correct its CIN or set its sector (None clears
        it); None when it does not exist. Raises `CompanyConflict` when the
        CIN belongs to another Company."""
        company = await self._companies.get(company_id)
        if company is None:
            return None
        new_name = company.name if name is None else _clean_name(name)
        new_cin = company.cin if cin is None else _clean_cin(cin)
        new_sector = company.sector if isinstance(sector, _Unset) else _clean_sector(sector)
        detail: dict[str, object] = {
            label: [old, new]
            for label, old, new in (
                ("name", company.name, new_name), ("cin", company.cin, new_cin),
                ("sector", company.sector, new_sector),
            )
            if old != new
        }
        if not detail:
            return _company_view(company)
        if not await self._companies.update(
            company, cin=new_cin, name=new_name, sector=new_sector
        ):
            raise CompanyConflict(f"a Company with CIN {new_cin} already exists")
        await self._companies.record_change(
            company_id, invitee_id=invitee_id, action="update", detail=detail
        )
        return _company_view(company)

    async def identifiers(self, company_id: str) -> list[IdentifierView]:
        return [_identifier_view(i) for i in await self._companies.identifiers(company_id)]

    async def add_identifier(
        self, company_id: str, *, kind: str, value: str, invitee_id: str
    ) -> IdentifierView | None:
        """Add an NSE symbol, BSE code, ISIN or alias; None when the Company
        does not exist. Raises `CompanyConflict` when any Company already has
        that (type, value) -- spelling aside, for aliases."""
        if kind not in IDENTIFIER_KINDS:
            raise InvalidCompanyInput(f"{kind!r} is not one of {', '.join(IDENTIFIER_KINDS)}")
        canonical, key = normalize_identifier(kind, value), identifier_key(kind, value)
        if canonical is None or key is None:
            raise InvalidCompanyInput(f"{value!r} is not a valid {kind}")
        if await self._companies.get(company_id) is None:
            return None
        row = await self._companies.add_identifier(
            company_id, kind=kind, value=canonical, key=key
        )
        if row is None:
            raise CompanyConflict(f"the {kind} {canonical!r} already belongs to a Company")
        await self._companies.record_change(
            company_id, invitee_id=invitee_id, action="add_identifier",
            detail={"type": kind, "value": canonical},
        )
        return _identifier_view(row)

    async def remove_identifier(
        self, company_id: str, identifier_id: str, *, invitee_id: str
    ) -> bool:
        """False when the Company has no such identifier."""
        row = await self._companies.remove_identifier(company_id, identifier_id)
        if row is None:
            return False
        await self._companies.record_change(
            company_id, invitee_id=invitee_id, action="remove_identifier",
            detail={"type": row.kind, "value": row.value},
        )
        return True

    async def changes(self, company_id: str) -> list[ChangeView]:
        """Every manual change to the Company, oldest first."""
        return [_change_view(c, email) for c, email in await self._companies.changes(company_id)]

    async def _names(self) -> list[tuple[Company, list[str]]]:
        """Each Company with every name it answers to: its registered name,
        its CIN and each identifier's value. The registry holds one row per
        issuer, so matching runs here through `fdi.core.company_names` rather
        than as SQL re-implementing its spelling rules."""
        by_company: dict[str, list[str]] = {}
        for ident in await self._companies.identifiers():
            by_company.setdefault(ident.company_id, []).append(ident.value)
        return [
            (c, [c.name, c.cin, *by_company.get(c.id, [])]) for c in await self._companies.all()
        ]

    async def search(self, query: str) -> list[CompanyView]:
        """Companies whose name, CIN, alias or exchange identifier contains
        `query` as whole words, or whose name `query` abbreviates ("TCS" for
        Tata Consultancy Services) -- exact matches first, then whole words,
        then abbreviations, by name within each."""
        hits: list[tuple[int, Company]] = []
        for company, names in await self._names():
            if any(is_same_name(query, n) for n in names):
                hits.append((0, company))
            elif any(matches_query(query, n) for n in names):
                hits.append((1, company))
            elif any(matches_initialism(query, n) for n in names):
                hits.append((2, company))
        hits.sort(key=lambda hit: hit[0])  # stable: name order within each group
        return [_company_view(company) for _, company in hits]

    async def resolve_company(self, query: str) -> CompanyResolution:
        """Resolve a Company name, alias, identifier or CIN to the one Company
        it names, with that Company's Reports by Fiscal year -- the call
        agents (S4-S8) scope a question with, so it never depends on a
        `doc_key`. Exact names only, spelling aside: "Reliance" alone is a
        search, not a resolution -- and so is an abbreviation ("TCS"), which
        `search` answers with every Company whose initials it is. The Reports
        are `company_reports`' own, so its ordering is the only one there is."""
        exact = [
            company for company, names in await self._names()
            if any(is_same_name(query, n) for n in names)
        ]
        if len(exact) == 1:
            company = _company_view(exact[0])
            return CompanyResolution(
                query=query, company=company,
                reports=await self.company_reports(company.id), candidates=[company],
            )
        candidates = [_company_view(c) for c in exact] if exact else await self.search(query)
        return CompanyResolution(query=query, company=None, candidates=candidates)

    async def list_companies(self) -> list[CompanyView]:
        return [_company_view(c) for c in await self._companies.all()]

    async def summarise(self, companies: list[CompanyView]) -> list[CompanySummary]:
        """Each Company with its Report count, newest Fiscal year and last
        activity -- one query for them all, whatever their number."""
        rows = await self._companies.summaries()
        out: list[CompanySummary] = []
        for c in companies:
            row = rows.get(c.id)
            out.append(CompanySummary(
                company=c,
                report_count=row["report_count"] if row else 0,
                latest_fiscal_year=row["latest_fiscal_year"] if row else None,
                last_activity_at=row["last_activity_at"] if row else None,
            ))
        return out

    # --- uploading a Report into a Company (UX2, #83) ------------------------

    async def version_key(
        self, company_id: str, *, filename: str, fiscal_year: str | None,
        report_type: str, replaces: str | None = None,
    ) -> str:
        """The `doc_key` an upload into a Company takes, so that it becomes a
        new version of the right Report (S2.6): the Report it `replaces`;
        else the one standing for the same Fiscal year and type; else a key
        of its own for that year and type -- or, with no Fiscal year given,
        for its filename. Raises `InvalidCompanyInput` when `replaces` is not
        one of this Company's Reports, or the Fiscal year is malformed."""
        if replaces is not None:
            doc = await self._companies.report(replaces)
            if doc is None or doc.company_id != company_id:
                raise InvalidCompanyInput(f"{replaces} is not a Report of this Company")
            return doc.doc_key or doc.id
        if fiscal_year is not None:
            label = self.fiscal_year_label(fiscal_year)
            current = await self._companies.current_report(
                company_id, fiscal_year=label, report_type=report_type
            )
            if current is not None and current.doc_key:
                return current.doc_key
            return f"company/{company_id}/{label}/{report_type}"
        return f"company/{company_id}/{filename}"

    @staticmethod
    def check_report_type(report_type: str) -> None:
        if report_type not in REPORT_TYPES:
            raise InvalidCompanyInput(f"{report_type!r} is not one of {', '.join(REPORT_TYPES)}")

    @staticmethod
    def fiscal_year_label(fiscal_year: str) -> str:
        """"FY2024-25" for any spelling `fiscal_year_period` accepts; raises
        `InvalidCompanyInput` otherwise."""
        period = fiscal_year_period(fiscal_year)
        if period is None:
            raise InvalidCompanyInput(f"{fiscal_year!r} is not a Fiscal year like FY2024-25")
        return period[0]

    async def assert_upload(
        self, doc_id: str, *, company_id: str, invitee_id: str,
        fiscal_year: str | None, report_type: str,
    ) -> None:
        """File a just-uploaded Report under the Company an Invitee uploaded
        it into, as their assertion (`asserted_by_invitee`), with the report
        type and -- when they gave one -- the Fiscal year (theirs from then
        on, `confirmed_by_invitee`). Logged as an `assert_company` change.
        Runs in the upload's own transaction; the caller commits."""
        self.check_report_type(report_type)
        await self._companies.set_report_link(
            doc_id, company_id=company_id, link_status=LINKED,
            link_method=LINK_METHOD_ASSERTED,
        )
        detail: dict[str, object] = {"company_id": company_id, "report_type": report_type}
        if fiscal_year is not None:
            period = fiscal_year_period(fiscal_year)
            if period is None:
                raise InvalidCompanyInput(f"{fiscal_year!r} is not a Fiscal year like FY2024-25")
            label, start, end = period
            await self._companies.set_report_coverage(
                doc_id, fiscal_year=label, period_start=start, period_end=end,
                report_type=report_type, fiscal_year_method=LINK_METHOD_INVITEE,
            )
            detail["fiscal_year"] = label
        else:
            await self._companies.set_report_coverage(
                doc_id, fiscal_year=None, period_start=None, period_end=None,
                report_type=report_type, fiscal_year_method=None,
            )
        await self._companies.record_report_change(
            doc_id, invitee_id=invitee_id, action=CHANGE_ASSERT, detail=detail
        )

    async def get_company(self, company_id: str) -> CompanyView | None:
        company = await self._companies.get(company_id)
        return _company_view(company) if company is not None else None

    async def company_reports(self, company_id: str) -> list[ReportView]:
        """A Company's Reports, newest Fiscal year first, each dated Fiscal
        year once (a re-upload under another `doc_key` stands in for the
        older one; S2.6) -- `CompanyRepository.latest_documents` is the only
        place the order and that rule are decided."""
        return [
            await self._report_view(d) for d in await self._companies.latest_documents(company_id)
        ]

    async def report_documents(self, company_id: str) -> list[Document]:
        """The Document versions behind `company_reports` -- same rule, same
        order -- without building views: what the Retrieval service (S4)
        resolves a Company scope to. Reads no artifacts. A Report uploaded
        into the Company but printing another's CIN (awaiting confirmation)
        is listed by `company_reports` but never researched as this
        Company's until an Invitee confirms it."""
        return [
            d for d in await self._companies.latest_documents(company_id)
            if d.link_status != AWAITING_CONFIRMATION
        ]

    async def _report_view(self, doc: Document) -> ReportView:
        registry = RegistryRepository(self._s)
        basis = await read_artifact(registry, self._store, doc.id, BasisStage.name)
        issuer = await read_artifact(registry, self._store, doc.id, IssuerStage.name) or {}
        latest = {stage: run.status for stage, run in (await registry.latest_runs(doc.id)).items()}
        changes = await self._companies.report_changes(doc.id)
        manual_link = doc.link_method == LINK_METHOD_INVITEE
        awaiting = doc.link_status == AWAITING_CONFIRMATION and not manual_link
        link_reason = None if manual_link else _str_or_none(issuer.get("reason"))
        asserted: Company | None = None
        if doc.link_method == LINK_METHOD_ASSERTED and doc.company_id is not None:
            asserted = await self._companies.get(doc.company_id)
            printed = issuer.get("cin")
            if asserted is not None and awaiting and isinstance(printed, str):
                link_reason = _disagreement(
                    asserted, printed, await self._companies.get_by_cin(printed)
                )
            elif asserted is not None and not awaiting:
                link_reason = "uploaded into this Company by an Invitee"
        failed = sorted(s for s, status in latest.items() if status == StageStatus.FAILED)
        return ReportView(
            company_id=doc.company_id,
            link_reason=link_reason,
            candidates=(
                await self._candidates(issuer, asserted=asserted) if awaiting else None
            ),
            uploaded_at=doc.created_at,
            stages_done=sum(1 for status in latest.values() if status == StageStatus.DONE),
            stages_total=len(REGISTRY.all()),
            failed_stage=failed[0] if failed else None,
            fiscal_year_method=doc.fiscal_year_method,
            last_change=_report_change_view(*changes[-1]) if changes else None,
            doc_id=doc.id, doc_key=doc.doc_key, version=doc.version, filename=doc.filename,
            fiscal_year=doc.fiscal_year,
            fiscal_year_confidence=_str_or_none(issuer.get("fiscal_year_confidence")),
            fiscal_year_reason=_str_or_none(issuer.get("fiscal_year_reason")),
            period_start=doc.period_start,
            period_end=doc.period_end, report_type=doc.report_type,
            link_status=doc.link_status, link_method=doc.link_method,
            bases_present=tuple(bases_present(basis)) if basis is not None else (),
            processing_status=processing_status(latest),
            page_count=await registry.page_count(doc.id),
        )


def _disagreement(asserted: Company, printed_cin: str, other: Company | None) -> str:
    """Why a Report uploaded into `asserted` awaits confirmation."""
    whose = f" of {other.name}" if other is not None else ", which no Company has yet"
    return (f"uploaded into {asserted.name} ({asserted.cin}), but the Report prints "
            f"the CIN {printed_cin}{whose}")


async def resolve_and_commit(
    *, session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore, doc_id: str
) -> ReportLink:
    """`resolve_report` in its own transaction -- what the worker runs once the
    issuer stage completes, and what the backfill runs per Report."""
    async with session_factory() as s:
        link = await CompanyRegistry(s, store).resolve_report(doc_id)
        await s.commit()
    return link


async def backfill_companies(
    *, session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore
) -> list[ReportLink]:
    """File every already-ingested Report by the same path a new upload takes:
    run the issuer stage (a cache hit when it already ran), then resolve the
    Report against the registry. A Report whose text stages have not
    completed is skipped -- it will be filed when its own chain reaches the
    issuer stage. Each Report runs and commits on its own: one that fails is
    reported as unfiled with the error, and the rest are still filed."""
    async with session_factory() as s:
        repo = RegistryRepository(s)
        ready: list[str] = []
        for doc in await repo.list_documents():
            runs = [await repo.latest_completed_run(doc.id, dep) for dep in IssuerStage.deps]
            if all(run is not None for run in runs):
                ready.append(doc.id)
    resolver = DagResolver(REGISTRY.all())
    links: list[ReportLink] = []
    for doc_id in ready:
        try:
            await run_stage(
                doc_id=doc_id, stage_name=ISSUER_STAGE, run_id=str(uuid.uuid4()),
                correlation_id=None, session_factory=session_factory, store=store,
                registry=REGISTRY, resolver=resolver,
            )
            links.append(
                await resolve_and_commit(
                    session_factory=session_factory, store=store, doc_id=doc_id
                )
            )
        except Exception as exc:  # noqa: BLE001 -- one Report's failure is its own outcome
            links.append(
                ReportLink(
                    doc_id=doc_id, company_id=None, cin=None, created_company=False,
                    reason=f"backfill failed: {exc!r}",
                )
            )
    return links
