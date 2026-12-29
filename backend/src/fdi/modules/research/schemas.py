"""Research's HTTP views: the request and response bodies of `/api/v1/research`,
`/research-reports`, `/analytics/results`, `/comparisons/results`, `/conversations`
and `/reports`."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from fdi.modules.agents.domain.conversations import MAX_SCOPE_COMPANIES
from fdi.modules.research.domain.report import ReportKind

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


# --------------------------------------------------------------------------
# Shapes
# --------------------------------------------------------------------------


class SessionIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2_000)
    company_id: Id | None = None
    conversation_id: Id | None = None


class SessionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2_000)
    status: Literal["active", "archived"] | None = None


class SessionOut(BaseModel):
    research_session_id: str
    title: str
    description: str
    status: str
    company_id: str | None
    conversation_id: str | None
    created_at: datetime
    updated_at: datetime


class SessionListOut(BaseModel):
    sessions: list[SessionOut]


class FindingOut(BaseModel):
    finding_id: str
    research_session_id: str
    run_id: str | None
    title: str
    description: str
    type: str
    status: str
    claims: list[dict[str, object]]
    concepts: list[str]
    fiscal_years: list[str]
    evidence_ids: list[str]
    created_at: datetime


class FindingListOut(BaseModel):
    research_session_id: str
    findings: list[FindingOut]


class SnapshotOut(BaseModel):
    evidence_id: str
    kind: str
    found: bool
    doc_id: str | None
    doc_key: str | None
    report_version: int | None
    company_id: str | None
    fiscal_year: str | None
    page: int | None
    section: str | None
    basis: str | None
    location: dict[str, object]
    content: str
    created_at: datetime


class SnapshotListOut(BaseModel):
    research_session_id: str
    evidence: list[SnapshotOut]


class AnalyticsResultOut(BaseModel):
    analytics_result_id: str
    research_session_id: str
    run_id: str | None
    metric: str
    company_id: str
    fiscal_year: str
    basis: str
    status: str
    value: str | None
    unit: str
    formula: str
    inputs: list[dict[str, object]]
    reasons: list[str]
    warnings: list[str]
    created_at: datetime


class ComparisonResultOut(BaseModel):
    comparison_result_id: str
    research_session_id: str
    run_id: str | None
    mode: str
    measure_kind: str
    measure: str
    comparable: bool
    subjects: list[dict[str, object]]
    values: list[dict[str, object]]
    verdicts: list[dict[str, object]]
    reasons: list[str]
    created_at: datetime


class ResultsOut(BaseModel):
    research_session_id: str
    analytics: list[AnalyticsResultOut]
    comparisons: list[ComparisonResultOut]


class ReportIn(BaseModel):
    research_session_id: Id
    kind: ReportKind = ReportKind.FINANCIAL_ANALYSIS
    title: str | None = Field(default=None, min_length=1, max_length=200)
    instructions: str = Field(default="", max_length=4_000)


class ReportAccepted(BaseModel):
    research_report_id: str
    research_session_id: str
    run_id: str
    job_id: str
    status: str = "generating"


class ReportOut(BaseModel):
    # Pinned (R11.4): FastAPI names a schema whose class name is taken twice
    # (companies has a ReportOut too) by its module -- the frontend's generated
    # types use `fdi__api__v1__research__ReportOut`, so the name it had before
    # the move stays. The pinned module no longer exists, so pickling or
    # get_type_hints through `__module__` would not find the class; nothing does.
    __module__ = "fdi.api.v1.research"

    research_report_id: str
    research_session_id: str
    run_id: str | None
    kind: str
    title: str
    instructions: str
    status: str
    error: str | None
    body: dict[str, object] | None
    formats: list[str]
    created_at: datetime
    updated_at: datetime


class ReportListOut(BaseModel):
    # Pinned (R11.4), as ReportOut: companies has a ReportListOut too.
    __module__ = "fdi.api.v1.research"

    reports: list[ReportOut]


class ExportOut(BaseModel):
    research_report_id: str
    format: str
    object_key: str
    url: str
    expires_in: int


_FY = Annotated[str, Field(pattern=r"^FY\d{4}(-\d{2})?$")]


_CompanyId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class ConversationIn(BaseModel):
    """Without a title the Conversation takes its first question as one.
    `company_ids` is its scope (one or more Companies); `company_id` is the
    single-Company form it replaces, still accepted."""

    title: str | None = Field(default=None, max_length=200)
    company_id: _CompanyId | None = None
    company_ids: list[_CompanyId] | None = Field(default=None, max_length=MAX_SCOPE_COMPANIES)


class ConversationPatchIn(BaseModel):
    """Rename, or change the Companies the next questions are about (an empty
    list widens it to every Report FDI holds). At least one of the two."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    company_ids: list[_CompanyId] | None = Field(default=None, max_length=MAX_SCOPE_COMPANIES)


class MessageContext(BaseModel):
    fiscal_years: list[_FY] = Field(default_factory=list, max_length=10)
    basis: Literal["consolidated", "standalone"] | None = None


class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=4_000)
    context: MessageContext = Field(default_factory=MessageContext)


class ConversationOut(BaseModel):
    conversation_id: str
    title: str
    # The scope's first Company (the single-Company form), and the scope.
    company_id: str | None
    company_ids: list[str] = Field(default_factory=list)
    messages: int
    created_at: datetime
    updated_at: datetime


class ConversationListOut(BaseModel):
    conversations: list[ConversationOut]
    # Pass as `cursor` for the next (older) page; None on the last page.
    next_cursor: str | None = None


class MessageOut(BaseModel):
    message_id: str
    seq: int
    role: str
    kind: str
    text: str
    run_id: str | None
    run_status: str | None = None
    claims: list[dict[str, object]] = Field(default_factory=list)
    not_verified: list[dict[str, object]] = Field(default_factory=list)
    citations: list[dict[str, object]] = Field(default_factory=list)
    scope: dict[str, object] | None = None
    created_at: datetime


class MessageListOut(BaseModel):
    conversation_id: str
    messages: list[MessageOut]


class PostedOut(BaseModel):
    conversation_id: str
    message_id: str
    run_id: str
    job_id: str
    status: str = "queued"
    # Set when this first question gave the Conversation its title.
    title: str | None = None


class ConversationEventOut(BaseModel):
    id: str
    run_id: str
    seq: int
    type: str
    payload: dict[str, object]
    created_at: datetime


class ConversationEventPageOut(BaseModel):
    conversation_id: str
    events: list[ConversationEventOut]
    finished: bool


class CompanyLinkIn(BaseModel):
    company_id: str
    # The Report already filed for that Company and Fiscal year, which this
    # one replaces: required when there is one (409 `existing_report`).
    replaces: str | None = None


class FiscalYearIn(BaseModel):
    # "FY2024-25" (also "2024-25", "FY2024-2025").
    fiscal_year: str
    # As `CompanyLinkIn.replaces`.
    replaces: str | None = None
