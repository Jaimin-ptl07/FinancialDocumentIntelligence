"""What the company registry reports (ADR-0003, S2.2-S2.4, UX2 #83): its
views of Reports and Companies, the link statuses and methods a Report is
filed with, and the readings of the issuer artifact those views are built from
(link status, CIN and name candidates). Plain values: `CompanyRegistry`
(`fdi.modules.companies.services.registry`) builds and returns them."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime

from fdi.modules.companies.repositories.companies import (
    AWAITING_CONFIRMATION as AWAITING_CONFIRMATION,
)
from fdi.modules.companies.repositories.companies import CHANGE_REPLACE as CHANGE_REPLACE
from fdi.modules.documents import StageStatus

REPORT_TYPE_ANNUAL = "annual_report"
# The report types an Invitee may upload as (UX2, #83). One for now: FDI
# reads annual reports; a new type is added here and nowhere else.
REPORT_TYPES: tuple[str, ...] = (REPORT_TYPE_ANNUAL,)

LINKED = "linked"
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
class ExistingReport:
    """The Report already filed for a Company, Fiscal year and type: what
    another one for them would replace, once an Invitee says so (ADR-0020)."""

    doc_id: str
    filename: str | None
    fiscal_year: str
    version: int | None
    uploaded_at: datetime | None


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
    none, what a search finds). With no candidate either, `suggestions` are
    the Companies whose name the query nearly spells -- a likely typo, to be
    asked back ("Did you mean ...?") and never taken (#136)."""

    query: str
    company: "CompanyView | None"
    reports: "list[ReportView]" = field(default_factory=list)
    candidates: "list[CompanyView]" = field(default_factory=list)
    suggestions: "list[CompanyView]" = field(default_factory=list)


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
    # While awaiting confirmation: the Report already filed for its Company
    # and Fiscal year, which confirming this one replaces (ADR-0020).
    existing_report: ExistingReport | None = None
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


def str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def processing_status(
    latest_run_status: Mapping[str, str], *, succeeded: Collection[str] = ()
) -> str:
    """A Report's readiness from the status of its latest run per stage, and the stages
    that ever succeeded: ready to research once it is searchable, which it stays while it
    is made again; otherwise failed if any stage failed; otherwise still processing."""
    if (_RESEARCH_READY_STAGE in succeeded
            or latest_run_status.get(_RESEARCH_READY_STAGE) == StageStatus.DONE):
        return "ready"
    if StageStatus.FAILED in latest_run_status.values():
        return "failed"
    return "processing"


def iso_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def link_status_for(issuer: Mapping[str, object]) -> str:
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


def cin_candidates(issuer: Mapping[str, object]) -> tuple[CinCandidate, ...]:
    out: list[CinCandidate] = []
    for c in _mappings(issuer.get("cin_candidates")):
        cin = c.get("cin")
        if not isinstance(cin, str):
            continue
        evidence = c.get("evidence")
        page = evidence.get("page") if isinstance(evidence, Mapping) else None
        out.append(
            CinCandidate(
                cin=cin, name=str_or_none(c.get("name")),
                page=page if isinstance(page, int) and not isinstance(page, bool) else None,
            )
        )
    return tuple(out)


def name_candidates(issuer: Mapping[str, object]) -> tuple[str, ...]:
    names = (str_or_none(n.get("name")) for n in _mappings(issuer.get("name_candidates")))
    return tuple(n for n in names if n is not None)
