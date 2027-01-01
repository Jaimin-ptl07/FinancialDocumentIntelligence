"""Companies' HTTP views: the Pydantic bodies more than one router serves --
`/api/v1/companies` (`fdi.modules.companies.routers.companies`) and
`/api/v1/reports` (research's) -- and the cross-document entity views of `POST
/entities/resolve`. The mappers from the registry's values to these bodies are
in `fdi.modules.companies.presenters` (schemas sit below services)."""

from datetime import date, datetime

from pydantic import BaseModel, Field

from fdi.modules.documents import ProcessingOut


class CompanyOut(BaseModel):
    id: str
    cin: str
    name: str
    # Free text an Invitee entered (UX2); None until one does.
    sector: str | None = None


class ChangeOut(BaseModel):
    action: str
    invitee_id: str
    invitee_email: str
    at: datetime
    detail: dict[str, object]


class CinCandidateOut(BaseModel):
    cin: str
    name: str | None
    page: int | None


class ExistingReportOut(BaseModel):
    """The Report already filed for a Company, Fiscal year and type, which
    another one replaces only when the request names it (`replaces`). Also the
    `existing_report` member of the 409 that refuses one that does not."""

    doc_id: str
    filename: str | None
    fiscal_year: str
    version: int | None
    uploaded_at: datetime | None


class CandidatesOut(BaseModel):
    """What an Invitee chooses between for a Report awaiting confirmation."""

    cins: list[CinCandidateOut]
    names: list[str]
    companies: list[CompanyOut]


class ReportOut(BaseModel):
    # Pinned (R11.4): FastAPI names a schema whose class name is taken twice
    # (research has a ReportOut too) by its module -- the frontend's generated
    # types use `fdi__api__v1__companies__ReportOut`, so the name it had before
    # the move stays.
    __module__ = "fdi.api.v1.companies"

    doc_id: str
    doc_key: str | None
    version: int | None
    filename: str | None
    fiscal_year: str | None
    fiscal_year_confidence: str | None
    fiscal_year_reason: str | None
    # None (read by the issuer stage) or "confirmed_by_invitee".
    fiscal_year_method: str | None
    period_start: date | None
    period_end: date | None
    report_type: str | None
    company_id: str | None
    link_status: str | None
    link_method: str | None
    # Why the issuer stage could or could not file it (None once an Invitee
    # has); `candidates` only while awaiting confirmation.
    link_reason: str | None
    candidates: CandidatesOut | None
    # While awaiting confirmation: the Report it would replace, if its Company
    # already has one for its Fiscal year (ADR-0020).
    existing_report: ExistingReportOut | None = None
    # The latest manual change to its Company or Fiscal year: who and when.
    last_change: ChangeOut | None
    bases_present: list[str]
    # "ready" once it can be searched, "failed" or "processing": kept for callers that only
    # ask whether it can be researched. `processing` says what happened, in plain words.
    processing_status: str
    processing: ProcessingOut
    # Pages as OCR read them; None before OCR has run.
    page_count: int | None = None
    # UX2 (#83): when it was uploaded, and how far ingestion has got.
    uploaded_at: datetime | None = None
    stages_done: int = 0
    stages_total: int = 0
    failed_stage: str | None = None


class ReportListOut(BaseModel):
    """Newest Fiscal year first."""

    # Pinned (R11.4): FastAPI names a schema whose class name is taken twice
    # (research has a ReportListOut too) by its module -- the frontend's generated
    # types use `fdi__api__v1__companies__ReportListOut`, so the name it had before
    # the move stays.
    __module__ = "fdi.api.v1.companies"

    reports: list[ReportOut]


class ChangeListOut(BaseModel):
    changes: list[ChangeOut]


# --- POST /entities/resolve: corpus-level cross-document entity resolution ---


class EntityMemberView(BaseModel):
    doc_id: str
    doc_key: str | None
    version: int | None
    section_count: int
    concept_count: int
    quality_ok: bool


class QualityTrendPoint(BaseModel):
    version: int | None
    ok: bool
    error_count: int
    warning_count: int


class EntityView(BaseModel):
    schema_version: int
    entity_id: str
    member_count: int
    members: list[EntityMemberView]
    concepts: list[str]
    # presence value is a member version (int) or, for a version-less member, its doc_id (str)
    concept_presence: dict[str, list[int | str]]
    quality_trend: list[QualityTrendPoint]


class EntityResolveRequest(BaseModel):
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)


class EntitiesView(BaseModel):
    schema_version: int
    threshold: float
    entity_count: int
    entities: list[EntityView]
    unresolved: list[str]
