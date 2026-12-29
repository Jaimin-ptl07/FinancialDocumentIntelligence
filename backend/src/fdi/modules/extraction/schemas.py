"""Extraction's request and response views for the configured schema document's
routes (`fdi.modules.extraction.routers.schema_document`) and the `extract` job's
result (re-validated by `GET /jobs/{job_id}/result`). Also the
`/api/v1/extraction-schemas` and `/api/v1/extractions` views."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ExtractRequest(BaseModel):
    doc_key: str
    module: str | None = None
    # When False (the default), a persisted record for this exact
    # (doc_id, schema) pair is served as-is -- no retrieval, no LLM calls.
    # Set True to discard it and re-run extraction from scratch.
    force: bool = False


class BoundingRegionView(BaseModel):
    """One page-scoped bounding region, in the shape `ocr`/`provenance`
    already store: `page_number` plus Azure's flat coordinate list."""

    page_number: int | None = None
    polygon: list[object] = []


class BoundingRegionsView(BaseModel):
    """A field's bounding geometry, split by period. `current` is always a
    list (possibly the whole-table/whole-section fallback box); `prior` is
    [] for a non-dual-period field or when no prior-column cell was found."""

    current: list[BoundingRegionView] = []
    prior: list[BoundingRegionView] = []


class ExtractSourceView(BaseModel):
    page: int | None
    snippet: str | None
    evidence_ids: list[str]
    # {current, prior}, not a flat list -- see 2026-07-25 design. A record
    # persisted before this change (schema_version 1) will not validate here;
    # EXTRACTION_RECORD_VERSION was bumped alongside this so a v1 record is a
    # cache miss (re-extracted fresh), never fed to this validator.
    bounding_regions: BoundingRegionsView = BoundingRegionsView()


class ExtractFieldView(BaseModel):
    field_name: str
    value: object
    source: ExtractSourceView
    confidence: float


class ExtractDocumentView(BaseModel):
    doc_key: str
    doc_id: str
    module: str | None
    field_count: int
    fields: list[ExtractFieldView]


class SchemaView(BaseModel):
    """The current field-extraction schema plus the counts a UI header
    shows. `source` is "store" (an edited copy in the artifact bucket) or
    "seed" (the immutable on-disk file, when nothing has been saved yet).
    The document field is named `schema_document`, not `schema`, because
    `schema` shadows a BaseModel attribute."""

    version: str
    source: str
    module_count: int
    unit_count: int
    field_count: int
    schema_document: dict[str, object]


class SchemaWriteRequest(BaseModel):
    base_version: str
    schema_document: dict[str, object]


class SchemaValidateRequest(BaseModel):
    schema_document: dict[str, object]


class SchemaValidationView(BaseModel):
    valid: bool
    errors: list[str]
    module_count: int
    unit_count: int
    field_count: int


# == `/api/v1/extraction-schemas` (routers.schemas): its request and response views,
# kept out of the router

class DerivationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str = "sum"
    inputs: list[str | dict[str, object]] = []


class FieldBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str | None = None
    data_type: str | None = None
    unit: str | None = None
    instructions: str | None = None
    statement: str | None = None
    group: str | None = None
    tag: str | None = None
    aliases: list[str] | None = None
    note_aliases: list[str] | None = None
    periods: list[str] | None = None
    allowed_values: list[str] | None = None
    origin: str | None = None
    derivation: DerivationIn | None = None
    required: bool | None = None
    validation: dict[str, object] | None = None
    extra: dict[str, object] | None = None


class FieldIn(FieldBody):
    """A Field as submitted. Omit `field_id` for a new Field; keep it to
    edit an existing one (its identity, and its cached reads, survive)."""

    field_id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    # Read-only (served on versions): accepted and ignored, so a client can
    # PUT back exactly the Fields it GOT.
    definition_hash: str | None = Field(default=None, exclude=True)


class FieldPatch(FieldBody):
    name: str | None = Field(default=None, min_length=1, max_length=200)


class GroupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=64)
    title: str | None = None
    retrieval_query: str = Field(min_length=1, max_length=4000)
    locator_keywords: list[str] = []
    basis_preference: str = "standalone"
    statement: str | None = None


class CopyFrom(BaseModel):
    schema_id: str
    version: int | None = Field(default=None, ge=1)


class SchemaCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    copy_from: CopyFrom | None = None


class SchemaPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class DraftReplace(BaseModel):
    revision: int = Field(ge=0)
    fields: list[FieldIn]
    groups: list[GroupIn] = []
    review_threshold: float | None = Field(default=None, ge=0.0, le=1.0)


class FieldCreate(BaseModel):
    revision: int = Field(ge=0)
    field: FieldIn


class FieldUpdate(BaseModel):
    revision: int = Field(ge=0)
    changes: FieldPatch


class PublishIn(BaseModel):
    revision: int = Field(ge=0)
    notes: str = Field(
        min_length=1, max_length=4000,
        description="The change note, stored on the version. Required and not blank.",
    )


class ForkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int | None = Field(
        default=None, ge=1, description="The published version to fork; default the latest."
    )
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class RevisionIn(BaseModel):
    """A draft write that carries no content of its own (restore, discard):
    it still names the revision it was based on."""

    revision: int = Field(ge=0)


class DraftValidateIn(BaseModel):
    """Leave both out to validate the stored draft; send the Fields (and
    groups) about to be saved to validate those instead. Entries are taken
    as raw objects, so every problem comes back as an issue, not a 422."""

    fields: list[dict[str, object]] | None = None
    groups: list[dict[str, object]] | None = None


# -- responses --------------------------------------------------------------


class LineageOut(BaseModel):
    """Where a fork came from. `schema_id` is null once the source is gone."""

    schema_id: str | None
    name: str | None
    version: int | None


class DraftStatusOut(BaseModel):
    """The draft against the latest version: `change_count` Fields added,
    removed or changed since `base_version`."""

    revision: int
    base_version: int | None
    field_count: int
    unpublished: bool
    change_count: int
    added: int
    removed: int
    changed: int


class SchemaOut(BaseModel):
    id: str
    name: str
    description: str
    is_standard: bool
    owned_by_me: bool
    owner_user_id: str | None
    owner_kind: Literal["fdi", "me", "other"] = Field(
        description="`fdi`: a read-only system schema (owner null). `me`: the caller's."
    )
    owner_email: str | None
    latest_version: int | None
    field_count: int = Field(description="Fields in the latest published version.")
    draft: DraftStatusOut
    forked_from: LineageOut | None
    last_run_at: datetime | None = Field(
        description="When the caller last started an Extraction run of this schema."
    )
    created_at: datetime
    updated_at: datetime


class SchemaListOut(BaseModel):
    schemas: list[SchemaOut]


class FieldOut(BaseModel):
    field_id: str
    name: str
    description: str
    data_type: str
    unit: str | None
    instructions: str
    statement: str | None
    group: str | None
    tag: str | None
    aliases: list[str]
    note_aliases: list[str]
    periods: list[str]
    allowed_values: list[str]
    origin: str
    derivation: dict[str, object] | None
    required: bool
    validation: dict[str, object]
    extra: dict[str, object]
    definition_hash: str | None = None


class GroupOut(BaseModel):
    key: str
    title: str
    retrieval_query: str
    locator_keywords: list[str]
    basis_preference: str
    statement: str | None


class VersionSummaryOut(BaseModel):
    version: int
    definition_hash: str
    field_count: int
    notes: str
    published_by: str | None
    published_by_email: str | None = None
    published_at: datetime
    source_version: str | None


class VersionListOut(BaseModel):
    versions: list[VersionSummaryOut]


class VersionOut(VersionSummaryOut):
    schema_id: str
    review_threshold: float
    groups: list[GroupOut]
    fields: list[FieldOut]


class FieldChangeOut(BaseModel):
    field_id: str
    name: str
    changed: list[str]


class DiffOut(BaseModel):
    added: list[FieldOut]
    removed: list[FieldOut]
    changed: list[FieldChangeOut]


class VersionDiffOut(DiffOut):
    from_version: int
    to_version: int


class DraftOut(BaseModel):
    schema_id: str
    revision: int
    base_version: int | None
    review_threshold: float
    unpublished: bool
    groups: list[GroupOut]
    fields: list[FieldOut]
    changes: DiffOut


class IssueOut(BaseModel):
    message: str
    field_id: str | None
    group: str | None


class ValidationOut(BaseModel):
    """`valid` is false exactly when there is an error: what saving or
    publishing would refuse. Warnings never block."""

    valid: bool
    errors: list[IssueOut]
    warnings: list[IssueOut]
    field_count: int
    group_count: int


# == `/api/v1/extractions` and Extracted values (routers.extractions): its request and
# response views, kept out of the router

class ExtractionIn(BaseModel):
    schema_id: str
    version: int | None = Field(
        default=None, ge=1,
        description="The published version to run. Default: the latest. Not with use_draft.")
    use_draft: bool = Field(
        default=False,
        description="Run the schema's current draft as a dry run (owner only). The draft "
                    "is frozen into the run; its values are never authoritative.")
    report_ids: list[str] = Field(min_length=1, max_length=50)
    field_ids: list[str] | None = Field(
        default=None, description="Default: every Field of the version."
    )
    force_field_ids: list[str] = Field(
        default=[], description="Fields to read again even when their value is fresh."
    )


class ReviewIn(BaseModel):
    action: Literal["accepted", "corrected", "rejected"] = Field(
        description="accepted: the value as read is right; corrected: `value` replaces it; "
                    "rejected: it is wrong and nothing replaces it.")
    value: object = None
    note: str = Field(default="", max_length=4000)


# -- responses --------------------------------------------------------------


class RunAccepted(BaseModel):
    run_id: str
    job_id: str
    correlation_id: str
    status: str


class RunReportOut(BaseModel):
    doc_id: str
    status: str
    counts: dict[str, int]
    error: str | None


class RunSummaryOut(BaseModel):
    filled: int = Field(description="Fields read with a value (derived Fields excluded).")
    missing: int = Field(description="Fields with no value: not in the Report, failed, "
                                     "or not read yet.")
    low_confidence: int = Field(description="Filled, but under the review threshold.")
    reports: int
    reports_done: int


class RunOut(BaseModel):
    id: str
    schema_id: str
    version: int | None = Field(description="None for a draft run.")
    is_draft: bool
    draft_revision: int | None
    draft_base_version: int | None
    status: str
    field_ids: list[str] | None
    forced_field_ids: list[str]
    counts: dict[str, int]
    reports: list[RunReportOut]
    retry_of: str | None
    job_id: str | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_seconds: float | None
    started_by: str
    started_by_email: str | None
    summary: RunSummaryOut


class RunListOut(BaseModel):
    runs: list[RunOut]


class PlanCellOut(BaseModel):
    doc_id: str
    field_id: str
    action: str
    reason: str


class PlanOut(BaseModel):
    schema_id: str
    version: int | None = Field(description="None for a plan of the draft.")
    is_draft: bool
    to_extract: int
    model_calls: int = Field(
        description="Model calls the run makes when every reply is complete.")
    max_model_calls: int = Field(
        description="The most it can make: Fields a reply leaves out are asked for again.")
    summary: dict[str, int]
    cells: list[PlanCellOut]


class ReviewOut(BaseModel):
    action: str
    value: object
    note: str
    user_id: str
    created_at: datetime


class CorrectionOut(BaseModel):
    """A correction that is not in effect."""

    id: str
    value: object
    note: str
    user_id: str
    status: Literal["waiting", "refused"] = Field(
        description="waiting: Atlas has not allowed it yet, for example because an approver "
                    "has to decide; refused: it will never take effect, see `reason`.")
    reason: str | None
    created_at: datetime


class ValueOut(BaseModel):
    field_id: str
    status: str
    value: object
    value_as_read: object
    confidence: float | None
    basis: str | None
    read_id: str | None
    provenance: dict[str, object]
    problems: list[str]
    review: ReviewOut | None
    correction: CorrectionOut | None = None
    derived_from: list[str]
    missing_inputs: list[str]
    error: str | None
    read_at: datetime | None
    stale: bool


class ColumnOut(BaseModel):
    field_id: str
    name: str
    tag: str | None
    origin: str
    data_type: str
    unit: str | None


class ReportRowOut(BaseModel):
    doc_id: str
    doc_key: str | None
    fiscal_year: str | None
    company_id: str | None
    values: list[ValueOut]


class ResultTableOut(BaseModel):
    schema_id: str
    version: int | None = Field(description="None for a draft run's results.")
    is_draft: bool
    columns: list[ColumnOut]
    rows: list[ReportRowOut]


class CompareValueOut(BaseModel):
    value: object
    status: str
    confidence: float | None
    read_id: str | None


class CompareCellOut(BaseModel):
    doc_id: str
    change: Literal["changed", "new", "lost", "unchanged"]
    a: CompareValueOut | None
    b: CompareValueOut | None


class CompareFieldOut(BaseModel):
    key: str
    name: str
    tag: str | None
    field_id_a: str | None
    field_id_b: str | None
    matched_by: Literal["field_id", "tag"] | None
    counts: dict[str, int]
    cells: list[CompareCellOut]


class CompareReportOut(BaseModel):
    doc_id: str
    doc_key: str | None
    fiscal_year: str | None
    company_id: str | None


class CompareOut(BaseModel):
    run_a: RunOut
    run_b: RunOut
    reports: list[CompareReportOut]
    reports_only_in_a: list[str]
    reports_only_in_b: list[str]
    totals: dict[str, int]
    fields: list[CompareFieldOut]


class ReviewListOut(BaseModel):
    reviews: list[ReviewOut]
