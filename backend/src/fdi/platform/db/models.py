"""ORM models. Timestamps are server-side: the DB clock is the single source of
truth, and this keeps wall-clock out of artifact bodies (Global Constraint 6)."""

import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ColumnElement,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    or_,
    select,
    true,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, aliased, mapped_column


class Base(DeclarativeBase):
    pass


class StageStatus(enum.StrEnum):
    """Stage lifecycle states.

    `StrEnum`, not `(str, enum.Enum)` -- ruff UP042 rejects the latter, and it is
    right to. Both give `StageStatus.QUEUED == "queued"`, but on 3.11+ a
    str-mixin enum's `__format__` returns the *repr-ish* name: measured here on
    3.13.7, `f"{StageStatus.QUEUED}"` -> 'StageStatus.QUEUED', and so does
    `str()` and `%s`. Equality, `in`, and `"".join()` all still yield 'queued',
    so the mistake survives every obvious smoke test and surfaces only where a
    status reaches a log line or an f-string'd query -- the two places we would
    read it to debug something else. StrEnum renders 'queued' on every path.
    """

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Document(Base):
    __tablename__ = "document"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_document_checksum"),
        CheckConstraint(
            "link_status IN ('linked','awaiting_confirmation','unidentified')",
            name="ck_document_link_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    byte_size: Mapped[int | None] = mapped_column(nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    doc_key: Mapped[str | None] = mapped_column(String(256), nullable=True)
    version: Mapped[int | None] = mapped_column(nullable=True)
    # The Company this Report is filed under (ADR-0003); None until the
    # issuer stage + company registry have identified it.
    company_id: Mapped[str | None] = mapped_column(
        ForeignKey("company.id"), nullable=True, index=True
    )
    # Report metadata (S2.2, migration 0015), written by the company registry
    # from the issuer artifact. Statement bases are NOT here: they are read
    # from the basis segmentation ("bases present").
    fiscal_year: Mapped[str | None] = mapped_column(String(16), nullable=True)
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    report_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    link_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    link_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # None while `fiscal_year` is the issuer stage's reading;
    # "confirmed_by_invitee" once an Invitee corrected it (S2.3, migration
    # 0018) -- re-resolving the Report then leaves it alone.
    fiscal_year_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Company(Base):
    """A Company, identified by its CIN (ADR-0003). One CIN, one Company."""

    __tablename__ = "company"
    __table_args__ = (UniqueConstraint("cin", name="uq_company_cin"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    cin: Mapped[str] = mapped_column(String(21), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Free text an Invitee enters (UX2, #83, migration 0029); never identity.
    sector: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ReportLinkChange(Base):
    """One Invitee's confirm or correction of a Report's Company or Fiscal
    year -- who and when (S2.3). Append only; goes with its Report."""

    __tablename__ = "report_link_change"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), nullable=False, index=True
    )
    invitee_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    # clock_timestamp(): two changes in one transaction keep their order.
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class CompanyIdentifier(Base):
    """A hand-entered name or code a Company is known by (S2.4): an NSE
    symbol, BSE code, ISIN or alias. `key` is what makes two identifiers of a
    kind the same (`fdi.core.company_names.identifier_key`), so "RIL" and
    "r.i.l" cannot both be aliases; it is unique per kind across all
    Companies -- one ticker, one Company."""

    __tablename__ = "company_identifier"
    __table_args__ = (
        UniqueConstraint("kind", "key", name="uq_company_identifier_kind_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    company_id: Mapped[str] = mapped_column(
        ForeignKey("company.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class CompanyChange(Base):
    """One manual change to a Company -- who made it and when (S2.4). Append
    only: a removed identifier's row is gone, its removal stays here -- and a
    Company with a history cannot be deleted out from under it (RESTRICT)."""

    __tablename__ = "company_change"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    company_id: Mapped[str] = mapped_column(
        ForeignKey("company.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    invitee_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    # clock_timestamp(), not now(): two changes in one transaction still
    # get distinct, ordered times.
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class StageRun(Base):
    __tablename__ = "stage_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','done','failed')", name="ck_stage_run_status"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(ForeignKey("document.id"), index=True, nullable=False)
    stage_name: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    stage_version: Mapped[int] = mapped_column(nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    output_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    artifact_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class EvalRun(Base):
    __tablename__ = "eval_run"
    __table_args__ = (
        Index("ix_eval_run_dataset_metric", "dataset_name", "metric_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    candidate_name: Mapped[str] = mapped_column(String(128), nullable=False)
    candidate_version: Mapped[int] = mapped_column(nullable=False)
    dataset_name: Mapped[str] = mapped_column(String(128), nullable=False)
    dataset_version: Mapped[int] = mapped_column(nullable=False)
    metric_name: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate: Mapped[float] = mapped_column(Float(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EvalCaseResult(Base):
    __tablename__ = "eval_case_result"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    eval_run_id: Mapped[str] = mapped_column(
        ForeignKey("eval_run.id"), index=True, nullable=False
    )
    case_id: Mapped[str] = mapped_column(String(128), nullable=False)
    score: Mapped[float] = mapped_column(Float(), nullable=False)


class OcrUsageEvent(Base):
    """One real (cache-miss) Azure Document Intelligence `analyze()` call.
    Always doc- and stage_run-scoped: OCR only ever runs inside `run_stage`
    for one document. Costing feature (docs/superpowers/specs/2026-07-28-
    costing-feature-design.md); INR cost is computed at read time from
    `page_count`, never stored here."""

    __tablename__ = "ocr_usage_event"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(ForeignKey("document.id"), index=True, nullable=False)
    stage_run_id: Mapped[str] = mapped_column(
        ForeignKey("stage_run.id"), index=True, nullable=False
    )
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    page_count: Mapped[int] = mapped_column(nullable=False)
    azure_model: Mapped[str] = mapped_column(String(64), nullable=False)
    duration_ms: Mapped[int] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LlmUsageEvent(Base):
    """One real Azure OpenAI chat.completions.create() call, across all
    four call sites (semantic classification, FOG concept mapping, schema-
    driven extraction, the /ask agent loop). `doc_id`/`stage_run_id` are
    nullable: `/ask` is corpus-wide (doc_id NULL), and both `/ask` and
    `/extract/document` run OUTSIDE run_stage entirely (stage_run_id NULL)
    -- only the `semantic` and `fog_mapping` stages' calls carry a real
    stage_run_id. Costing feature (docs/superpowers/specs/2026-07-28-
    costing-feature-design.md); INR cost is computed at read time from
    input_tokens/output_tokens, never stored here.

    `fog_mapping` was added to the source set in migration 0009. Its
    absence was not a cosmetic gap: the constraint is enforced on INSERT,
    so every mapping call raised CheckViolationError while recording the
    usage it had ALREADY spent money on, and the stage died mid-run. A
    billing ledger that rejects a real charge is worse than one that
    misses it -- it takes the work down with it.

    `eval_judge` (migration 0013) is the answer-quality eval's optional LLM
    judge: eval spend, recorded under its own source so it never reads as
    product spend.

    Migration 0033 (LLM observability O1) says what each call WAS: its
    operation, prompt name/version/hash, Agent task and step (the
    `CallMeta`), what Azure served (`deployment`, `model_version` =
    `resp.model`, `finish_reason`, `tool_calls`) and its trace (`trace_id`,
    `span_id`). And a call the model-call policy gave up on is a row too:
    `status='failed'`, its `error_kind` and `attempts`, no tokens. All new
    columns are nullable; rows before 0033 have them NULL and `status='ok'`."""

    __tablename__ = "llm_usage_event"
    __table_args__ = (
        CheckConstraint(
            "source IN ('semantic_classify','fog_mapping','extract_document',"
            "'ask_agent','eval_judge','agent_supervisor','agent_research',"
            "'agent_verification','agent_extraction','agent_analytics','agent_comparison',"
            "'agent_reporting','eval_fog_mapping','eval_extract_document','eval_ask_agent',"
            "'eval_agent_supervisor','eval_agent_research','eval_agent_verification',"
            "'eval_agent_extraction','eval_agent_analytics','eval_agent_comparison',"
            "'eval_agent_reporting','registry_test')",
            name="ck_llm_usage_event_source",
        ),
        CheckConstraint("status IN ('ok','failed')", name="ck_llm_usage_event_status"),
        Index("ix_llm_usage_event_trace", "trace_id"),
        Index("ix_llm_usage_event_run_operation", "agent_run_id", "operation"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str | None] = mapped_column(
        ForeignKey("document.id"), index=True, nullable=True
    )
    stage_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("stage_run.id"), index=True, nullable=True
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # The API job that spent it (migration 0012), NULL outside one. Not
    # correlation_id: that is caller-supplied, so it cannot prove whose
    # job a row belongs to.
    api_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("api_job.id"), index=True, nullable=True
    )
    # The Agent run that spent it (migration 0021), NULL outside one.
    agent_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_run.id"), index=True, nullable=True
    )
    # The Invitee it was spent for (migration 0026, S10): what the daily
    # spend cap sums. NULL for work done for nobody (pipeline stages).
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True
    )
    # Requests the model-call policy made for this call (migration 0026).
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1",
                                          default=1)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    input_tokens: Mapped[int] = mapped_column(nullable=False)
    output_tokens: Mapped[int] = mapped_column(nullable=False)
    duration_ms: Mapped[int] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Migration 0033: what the call was (CallMeta) ...
    operation: Mapped[str | None] = mapped_column(String(32), nullable=True)
    prompt_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_hash: Mapped[str | None] = mapped_column(String(12), nullable=True)
    agent_task_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_task.id", ondelete="SET NULL"), nullable=True
    )
    step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ... what Azure served ...
    deployment: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    finish_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    tool_calls: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ... whether it returned at all ...
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ok",
                                        default="ok")
    error_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # ... and where it sits in its trace (hex).
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    span_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Migration 0034 (registry R1): the model-config version that served it
    # and what it cost in USD when its prices were known.
    model_config_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 8), nullable=True)


class AppUser(Base):
    """An Invitee's account (ADR-0002). `app_user`, not `user`: USER is a
    reserved word in PostgreSQL, and quoting it forever to keep a prettier
    name buys nothing. There is no self-signup and no role column yet --
    accounts exist only because an admin CLI created them, and roles are the
    product path ADR-0002 deliberately defers.

    `password_hash` is an argon2id string (fdi.platform.security); it is
    never the password, and no view ever serialises this row."""

    __tablename__ = "app_user"
    __table_args__ = (UniqueConstraint("email", name="uq_app_user_email"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # RFC 5321's forward-mailbox ceiling (64 local + @ + 255 domain), not
    # the folklore 254, so no legal address is rejected by the column.
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(nullable=False, server_default=true())
    # UX7 (migration 0027, ADR-0018): an admin sees every Invitee's Audit
    # events; everyone else sees only their own. Granted only by
    # `fdi-admin grant-admin`, like accounts themselves.
    is_admin: Mapped[bool] = mapped_column(nullable=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ApiJob(Base):
    """One polled request to an expensive route (T5): `/ask`, document
    extraction, factsheet generation or an eval run.

    `params` is the validated request the route accepted; `result` is the
    body the route used to return inline -- JSON, or, for an XBRL factsheet,
    the XML document as a JSON string. Status is its own vocabulary, not
    `StageStatus`: a job SUCCEEDS (the caller's request was answered), a
    stage is DONE (an artifact exists); conflating them would make the jobs
    endpoint say `done` for ping runs and `succeeded` for these."""

    __tablename__ = "api_job"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('ask','extract','factsheet','eval','extraction','research_report',"
            "'llm_eval')",
            name="ck_api_job_kind"
        ),
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed')", name="ck_api_job_status"
        ),
        Index("ix_api_job_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    params: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    result: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # The lease the worker running this job holds (migration 0021): a
    # duplicate or redelivered message claims the job only once its holder's
    # heartbeat has gone stale. See fdi.pipeline.leases.
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class RefreshToken(Base):
    """One live refresh-token session row (ADR-0002).

    The cookie carries the raw token; this row stores only its SHA-256.
    Rotation is `revoked_at IS NULL -> revoked_at = now()` plus a fresh row,
    so replaying a rotated-or-logged-out token finds `revoked_at` set and
    fails. Rows are per-LOGIN, not per-user: the same Invitee may hold
    several concurrent sessions (laptop + phone), each dying independently."""

    __tablename__ = "refresh_token"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id"), index=True, nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Workspace(Base):
    """An Invitee's working set of Companies (S2.5): a focus list, never an
    access boundary (#16). Owned by one Invitee and visible only to them;
    nothing reads it to decide who may see a Company or Report."""

    __tablename__ = "workspace"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WorkspaceCompany(Base):
    """One Company in one Workspace. Both foreign keys cascade: deleting the
    Workspace or the Company removes the membership, never the other side."""

    __tablename__ = "workspace_company"

    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspace.id", ondelete="CASCADE"), primary_key=True
    )
    company_id: Mapped[str] = mapped_column(
        ForeignKey("company.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# --- Extraction schemas, reads and runs (S3, ADR-0004, migration 0019) -------


class ExtractionSchema(Base):
    """A named list of Fields. `owner_user_id` NULL means FDI owns it (the
    standard schema, identified by `standard_key`); only the owner edits,
    every Invitee reads, copies and runs (#16)."""

    __tablename__ = "extraction_schema"
    __table_args__ = (
        Index("ix_extraction_schema_forked_from", "forked_from_schema_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("app_user.id"), index=True, nullable=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    standard_key: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    # Lineage (#86, migration 0031): the schema and published version this
    # one was forked from. NULL for a schema created empty.
    forked_from_schema_id: Mapped[str | None] = mapped_column(
        ForeignKey("extraction_schema.id", name="fk_extraction_schema_forked_from",
                   ondelete="SET NULL"),
        nullable=True,
    )
    forked_from_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ExtractionSchemaVersion(Base):
    """A published, immutable version. Its Fields are `ExtractionField` rows."""

    __tablename__ = "extraction_schema_version"
    __table_args__ = (
        UniqueConstraint("schema_id", "version", name="uq_extraction_schema_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    schema_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_schema.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    review_threshold: Mapped[float] = mapped_column(Float, nullable=False)
    groups: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    field_count: Mapped[int] = mapped_column(Integer, nullable=False)
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    source_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_by: Mapped[str | None] = mapped_column(ForeignKey("app_user.id"), nullable=True)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ExtractionField(Base):
    """One Field of one published version. `field_id` is the identity the
    Field keeps across versions; `definition` is
    `fdi.core.extraction_schema.field_to_mapping`."""

    __tablename__ = "extraction_field"
    __table_args__ = (
        UniqueConstraint("version_id", "field_id", name="uq_extraction_field_identity"),
        UniqueConstraint("version_id", "position", name="uq_extraction_field_position"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_schema_version.id", ondelete="CASCADE"), nullable=False
    )
    field_id: Mapped[str] = mapped_column(String(36), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    definition: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class ExtractionSchemaDraft(Base):
    """A schema's one mutable draft. `revision` increments on every write; a
    write naming a stale revision is refused, so two tabs never clobber."""

    __tablename__ = "extraction_schema_draft"

    schema_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_schema.id", ondelete="CASCADE"), primary_key=True
    )
    base_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    fields: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    groups: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    review_threshold: Mapped[float] = mapped_column(Float, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(ForeignKey("app_user.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ExtractionRun(Base):
    """One Extraction run. A run of a published version names it
    (`schema_version_id`); a **draft run** (#87, migration 0032) runs the
    schema's draft as a dry run and carries a frozen copy of the draft it
    ran (`draft_snapshot`), so it stays reproducible after the draft moves
    on. Draft runs' reads are never authoritative (ADR-0023)."""

    __tablename__ = "extraction_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','succeeded','partial','failed')",
            name="ck_extraction_run_status",
        ),
        CheckConstraint(
            "(is_draft AND schema_version_id IS NULL AND draft_snapshot IS NOT NULL)"
            " OR (NOT is_draft AND schema_version_id IS NOT NULL AND draft_snapshot IS NULL)",
            name="ck_extraction_run_definition",
        ),
        Index("ix_extraction_run_user_created", "user_id", "created_at"),
        Index("ix_extraction_run_user_schema", "user_id", "schema_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    schema_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_schema.id", name="fk_extraction_run_schema"), nullable=False
    )
    schema_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("extraction_schema_version.id"), nullable=True
    )
    is_draft: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    draft_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    api_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("api_job.id", ondelete="SET NULL"), nullable=True
    )
    retry_of: Mapped[str | None] = mapped_column(ForeignKey("extraction_run.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    field_ids: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    forced_field_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    counts: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ExtractionRunReport(Base):
    __tablename__ = "extraction_run_report"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_run.id", ondelete="CASCADE"), primary_key=True
    )
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    counts: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class FieldRead(Base):
    """One immutable read of one Field from one Report version (ADR-0004).
    Never updated, except to be marked superseded by a forced re-read."""

    __tablename__ = "field_read"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), nullable=False
    )
    field_id: Mapped[str] = mapped_column(String(36), nullable=False)
    cache_key: Mapped[str] = mapped_column(String(64), nullable=False)
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    retrieval_version: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    basis: Mapped[str | None] = mapped_column(String(16), nullable=True)
    provenance: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    answered: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("extraction_run.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    superseded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ValueReview(Base):
    """An Invitee's accept or correct of one read: beside it, never over it."""

    __tablename__ = "value_review"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    read_id: Mapped[str] = mapped_column(
        ForeignKey("field_read.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ExtractionRunItem(Base):
    """What one run did for one Field x Report, and why (the plan's reason)."""

    __tablename__ = "extraction_run_item"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_run.id", ondelete="CASCADE"), primary_key=True
    )
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), primary_key=True
    )
    field_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    read_id: Mapped[str | None] = mapped_column(
        ForeignKey("field_read.id", ondelete="SET NULL"), nullable=True
    )


def authoritative_read() -> ColumnElement[bool]:
    """A `field_read` FDI may stand behind (ADR-0023): one not made by a
    draft run (a published run's, `POST /extract/document`'s, or a run's
    since gone), or one a run of a PUBLISHED version has used since. A
    draft run's read becomes authoritative only when a published run adopts
    it (reuses it for free), never by being read. Every place a read feeds
    a Report view, a Financial fact or an agent tool filters on this.

    A predicate over extraction's own tables, kept beside them (R3.5) so a
    module's repository that reads reviewed values (facts') joins on
    extraction's models alone (Option 1)."""
    draft_run = aliased(ExtractionRun)
    adopting = aliased(ExtractionRun)
    made_by_draft = (
        select(draft_run.id)
        .where(draft_run.id == FieldRead.run_id, draft_run.is_draft.is_(True))
        .exists()
    )
    adopted = (
        select(ExtractionRunItem.run_id)
        .join(adopting, adopting.id == ExtractionRunItem.run_id)
        .where(ExtractionRunItem.read_id == FieldRead.id, adopting.is_draft.is_(False))
        .exists()
    )
    return or_(~made_by_draft, adopted)


# -- Financial facts (S5, ADR-0006): a rebuildable projection -----------------


class GraphNodeRow(Base):
    """One node of a Report's structure graph (migration 0039, ADR-0026).
    `id` is namespaced `{doc_id}:{bare_id}` by GraphLoadStage."""

    __tablename__ = "graph_node"
    __table_args__ = (
        CheckConstraint(
            "type IN ('document','section','paragraph','table','figure')",
            name="ck_graph_node_type",
        ),
        Index("ix_graph_node_doc_type", "doc_id", "type"),
    )

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("document.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str | None] = mapped_column(Text, nullable=True)


class GraphEdgeRow(Base):
    """One edge of a Report's structure graph. Both endpoints are nodes of the
    same Report; `doc_id` is carried so per-Report chain reads need no join."""

    __tablename__ = "graph_edge"
    __table_args__ = (
        PrimaryKeyConstraint("source_id", "target_id", "type", name="pk_graph_edge"),
        CheckConstraint("type IN ('CONTAINS','READING_ORDER')", name="ck_graph_edge_type"),
        Index("ix_graph_edge_target", "target_id"),
        Index("ix_graph_edge_doc_type", "doc_id", "type"),
    )

    source_id: Mapped[str] = mapped_column(
        String(80), ForeignKey("graph_node.id", ondelete="CASCADE"), nullable=False
    )
    target_id: Mapped[str] = mapped_column(
        String(80), ForeignKey("graph_node.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(24), nullable=False)
    doc_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("document.id", ondelete="CASCADE"), nullable=False
    )


class ConceptRow(Base):
    """A taxonomy Concept, seeded from the FDI standard schema. Never created
    by a model."""

    __tablename__ = "concept"

    tag: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    period_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_version: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FinancialProjection(Base):
    """What one Report version's projection was made from, and what it saw."""

    __tablename__ = "financial_projection"

    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), primary_key=True
    )
    company_id: Mapped[str | None] = mapped_column(ForeignKey("company.id"), nullable=True)
    fiscal_year: Mapped[str | None] = mapped_column(String(16), nullable=True)
    projection_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    observation_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    diagnostics: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    projected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FinancialObservationRow(Base):
    """One value one source states for Concept x Fiscal year x basis."""

    __tablename__ = "financial_observation"
    __table_args__ = (
        UniqueConstraint(
            "doc_id", "basis", "concept", "fiscal_year", "report_column", "source",
            name="uq_financial_observation_identity",
        ),
        Index("ix_financial_observation_fact", "company_id", "basis", "concept", "fiscal_year"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), nullable=False
    )
    company_id: Mapped[str] = mapped_column(ForeignKey("company.id"), nullable=False)
    basis: Mapped[str] = mapped_column(String(16), nullable=False)
    concept: Mapped[str] = mapped_column(ForeignKey("concept.tag"), nullable=False)
    fiscal_year: Mapped[str] = mapped_column(String(16), nullable=False)
    report_column: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    doc_key: Mapped[str | None] = mapped_column(String(256), nullable=True)
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    report_fiscal_year: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    printed: Mapped[str | None] = mapped_column(Text, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    scale: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    unit_printed: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Where the unit was read: `fdi.core.reporting_unit.UNIT_FROM_*` (#68).
    unit_source: Mapped[str] = mapped_column(String(24), nullable=False, server_default="")
    normalised: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    period_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    label: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    line_item: Mapped[str | None] = mapped_column(String(512), nullable=True)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    table_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_id: Mapped[str | None] = mapped_column(String(640), nullable=True)
    validation: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[str | None] = mapped_column(String(16), nullable=True)
    inputs: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    extracted_value_id: Mapped[str | None] = mapped_column(
        ForeignKey("field_read.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FinancialFactRow(Base):
    """The value the fact rule picks for Company x Concept x Fiscal year x
    basis. Written only by re-deriving it from Observations."""

    __tablename__ = "financial_fact"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "concept", "fiscal_year", "basis", name="uq_financial_fact_key"
        ),
        Index("ix_financial_fact_history", "company_id", "basis", "concept", "fiscal_year"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("company.id"), nullable=False)
    concept: Mapped[str] = mapped_column(ForeignKey("concept.tag"), nullable=False)
    fiscal_year: Mapped[str] = mapped_column(String(16), nullable=False)
    basis: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    selected_observation_id: Mapped[str] = mapped_column(
        ForeignKey("financial_observation.id", ondelete="CASCADE"), nullable=False
    )
    value: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    normalised: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    restated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    restatement_original_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    disagreement_original_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    derived_observation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    observation_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FinancialValidationRow(Base):
    """One of a Report version's graph checks, on one basis."""

    __tablename__ = "financial_validation"
    __table_args__ = (
        UniqueConstraint("doc_id", "basis", "rule_id", name="uq_financial_validation_rule"),
        Index("ix_financial_validation_tags", "tags", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), nullable=False
    )
    basis: Mapped[str] = mapped_column(String(16), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(256), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    expected: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    actual: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    delta: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)
    tolerance: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)


# --------------------------------------------------------------------------
# The agent runtime (S6, migration 0021, ADR-0008). The application record
# of each Agent run; its graph state lives only in LangGraph's checkpoints.
# --------------------------------------------------------------------------


class AgentRunRow(Base):
    """One execution of one Invitee request. Status vocabulary:
    `fdi.core.agent_runtime.RunStatus`."""

    __tablename__ = "agent_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','awaiting_approval','completed',"
            "'completed_partial','failed','cancelled')",
            name="ck_agent_run_status",
        ),
        CheckConstraint("dispatch_version >= 1", name="ck_agent_run_dispatch_version"),
        Index("ix_agent_run_user_created", "user_id", "created_at"),
        Index("ix_agent_run_status_heartbeat", "status", "heartbeat_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    company_id: Mapped[str | None] = mapped_column(
        ForeignKey("company.id", ondelete="SET NULL"), nullable=True
    )
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversation.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # S8: the Research session this run's Findings are saved into.
    research_session_id: Mapped[str | None] = mapped_column(
        ForeignKey("research_session.id", ondelete="SET NULL"), nullable=True, index=True
    )
    api_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("api_job.id"), nullable=True, unique=True
    )
    graph: Mapped[str] = mapped_column(String(32), nullable=False)
    request: Mapped[str] = mapped_column(Text, nullable=False)
    intent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    params: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    stop_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    plan: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    budget: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dispatches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    dispatch_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_event_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checkpoint_purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The prompt versions and model(s) the run used (migration 0022, S7).
    versions: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    # S10 (migration 0026): the submitting request's W3C traceparent, so the
    # worker's spans join its trace (ADR-0015); and what the run's events and
    # tool audit said, kept after retention deletes them.
    trace_parent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    activity_summary: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    activity_summarised_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AgentTaskRow(Base):
    """One piece of an Agent run handed to one specialist."""

    __tablename__ = "agent_task"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','running','completed','failed','cancelled','needs_review')",
            name="ck_agent_task_status",
        ),
        Index("ix_agent_task_run_id", "run_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("agent_run.id", ondelete="CASCADE"), nullable=False
    )
    specialist: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    dependencies: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    tool_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentEventRow(Base):
    """One Run event; `seq` is gap-free and monotonic per run."""

    __tablename__ = "agent_event"
    __table_args__ = (
        PrimaryKeyConstraint("run_id", "seq", name="pk_agent_event"),
        CheckConstraint("seq >= 1", name="ck_agent_event_seq"),
    )

    run_id: Mapped[str] = mapped_column(
        ForeignKey("agent_run.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AgentApprovalRow(Base):
    """An Invitee's yes/no before one consequential tool call."""

    __tablename__ = "agent_approval"
    __table_args__ = (
        UniqueConstraint("run_id", "tool_call_key", name="uq_agent_approval_call"),
        CheckConstraint(
            "status IN ('pending','approved','rejected','withdrawn')",
            name="ck_agent_approval_status",
        ),
        # UX4 (migration 0030): the decision's optional note, bounded.
        CheckConstraint(
            "note IS NULL OR char_length(note) <= 1000",
            name="ck_agent_approval_note_len",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("agent_run.id", ondelete="CASCADE"), nullable=False
    )
    tool_call_key: Mapped[str] = mapped_column(String(160), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    arguments_summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    decided_by: Mapped[str | None] = mapped_column(ForeignKey("app_user.id"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # UX4 (#85, migration 0030): what the Invitee wrote with their decision.
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AgentToolInvocationRow(Base):
    """One tool call an Agent run made -- the audit, and the record that lets
    a resumed step skip calls already made."""

    __tablename__ = "agent_tool_invocation"
    __table_args__ = (
        UniqueConstraint("run_id", "step", "tool_call_id", name="uq_agent_tool_invocation_call"),
        CheckConstraint(
            "write_class IN ('read_only','controlled_write','consequential_write')",
            name="ck_agent_tool_invocation_write_class",
        ),
        CheckConstraint(
            "status IN ('completed','failed','rejected')",
            name="ck_agent_tool_invocation_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("agent_run.id", ondelete="CASCADE"), nullable=False
    )
    task_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_task.id", ondelete="CASCADE"), nullable=True
    )
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_call_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    write_class: Mapped[str] = mapped_column(String(24), nullable=False)
    arguments: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # JSON, not JSONB: key order must survive (see migration 0021).
    result: Mapped[object | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OutboxEventRow(Base):
    """A broker message owed, written in the transaction that made it owed
    (ADR-0010). The relay publishes it and stamps `published_at`."""

    __tablename__ = "outbox_event"
    __table_args__ = (
        CheckConstraint("topic IN ('agent_run','api_job')", name="ck_outbox_event_topic"),
        Index(
            "ix_outbox_event_unsent", "available_at",
            postgresql_where="published_at IS NULL",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    topic: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# --------------------------------------------------------------------------
# Conversations (S7, migration 0022, ADR-0011).
# --------------------------------------------------------------------------


class ConversationRow(Base):
    """An Invitee's thread of questions and answers, about zero or more
    Companies (`company_ids`; `company_id` is its first, for readers that know
    one). Owned by the Invitee; nobody else may read it."""

    __tablename__ = "conversation"
    __table_args__ = (
        CheckConstraint("length(title) BETWEEN 1 AND 200", name="ck_conversation_title"),
        CheckConstraint("title_source IN ('default','auto','user')",
                        name="ck_conversation_title_source"),
        CheckConstraint("cardinality(company_ids) <= 10", name="ck_conversation_company_ids"),
        Index("ix_conversation_user_updated", "user_id", "updated_at"),
        Index("ix_conversation_company_ids", "company_ids", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    company_id: Mapped[str | None] = mapped_column(
        ForeignKey("company.id", ondelete="SET NULL"), nullable=True
    )
    company_ids: Mapped[list[str]] = mapped_column(
        ARRAY(String(36)), nullable=False, default=list,
        server_default=sql_text("'{}'::varchar[]"))
    title: Mapped[str] = mapped_column(Text, nullable=False)
    # default | auto (from the first question) | user (named by the Invitee)
    title_source: Mapped[str] = mapped_column(String(8), nullable=False, default="user",
                                              server_default="user")
    last_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ConversationMessageRow(Base):
    """One question (role user) or answer (role assistant), in order."""

    __tablename__ = "conversation_message"
    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_conversation_message_seq"),
        CheckConstraint("role IN ('user','assistant')", name="ck_conversation_message_role"),
        CheckConstraint(
            "kind IN ('question','answer','clarification','refusal','failure')",
            name="ck_conversation_message_kind"),
        Index("ix_conversation_message_run_id", "run_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_run.id", ondelete="SET NULL"), nullable=True
    )
    # JSON, not JSONB: replayed to the model as conversation memory.
    claims: Mapped[list[dict[str, object]] | None] = mapped_column(JSON, nullable=True)
    not_verified: Mapped[list[dict[str, object]] | None] = mapped_column(JSON, nullable=True)
    citations: Mapped[list[dict[str, object]] | None] = mapped_column(JSON, nullable=True)
    scope: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# --------------------------------------------------------------------------
# Research sessions (S8, design §7.3F, ADR-0013)
# --------------------------------------------------------------------------


class ResearchSessionRow(Base):
    """A saved investigation: its Findings, Evidence snapshots and results,
    owned by the Invitee who saved it. Optionally about one Company and
    attached to one Conversation (whose later answers extend it)."""

    __tablename__ = "research_session"
    __table_args__ = (
        CheckConstraint("length(title) BETWEEN 1 AND 200", name="ck_research_session_title"),
        CheckConstraint("status IN ('active','archived')", name="ck_research_session_status"),
        Index("ix_research_session_user_updated", "user_id", "updated_at"),
        Index("ix_research_session_company", "company_id"),
        Index("uq_research_session_conversation", "conversation_id", unique=True,
              postgresql_where="conversation_id IS NOT NULL"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    company_id: Mapped[str | None] = mapped_column(
        ForeignKey("company.id", ondelete="SET NULL"), nullable=True
    )
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversation.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ResearchFindingRow(Base):
    """One Finding: its Claims (JSON, replayed to models as memory -- not
    JSONB, which would reorder their keys), status, Concepts and years."""

    __tablename__ = "research_finding"
    __table_args__ = (
        UniqueConstraint("session_id", "finding_key", name="uq_research_finding_key"),
        CheckConstraint(
            "status IN ('verified','partially_verified','not_verified')",
            name="ck_research_finding_status"),
        CheckConstraint(
            "type IN ('figures','explanation','analysis','comparison','extraction')",
            name="ck_research_finding_type"),
        Index("ix_research_finding_session_created", "session_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("research_session.id", ondelete="CASCADE"), nullable=False
    )
    finding_key: Mapped[str] = mapped_column(String(128), nullable=False)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_run.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    claims: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False)
    concepts: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    fiscal_years: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    evidence_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EvidenceSnapshotRow(Base):
    """One Evidence as it was when a Finding was saved: its text and location,
    and the Report version it was read from. Evidence ids stay location-based
    (S4); the snapshot keeps the Finding checkable after a re-ingest."""

    __tablename__ = "evidence_snapshot"
    __table_args__ = (
        UniqueConstraint("session_id", "evidence_id", name="uq_evidence_snapshot"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("research_session.id", ondelete="CASCADE"), nullable=False
    )
    evidence_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    doc_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    doc_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    fiscal_year: Mapped[str | None] = mapped_column(String(16), nullable=True)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section: Mapped[str | None] = mapped_column(Text, nullable=True)
    basis: Mapped[str | None] = mapped_column(String(16), nullable=True)
    location: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    found: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AnalyticsResultRow(Base):
    """A Metric FDI computed, kept with its formula, inputs and their Evidence."""

    __tablename__ = "analytics_result"
    __table_args__ = (
        UniqueConstraint("session_id", "result_key", name="uq_analytics_result_key"),
        Index("ix_analytics_result_session", "session_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("research_session.id", ondelete="CASCADE"), nullable=False
    )
    result_key: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_run.id", ondelete="SET NULL"), nullable=True
    )
    metric: Mapped[str] = mapped_column(String(64), nullable=False)
    company_id: Mapped[str] = mapped_column(String(36), nullable=False)
    fiscal_year: Mapped[str] = mapped_column(String(16), nullable=False)
    basis: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    formula: Mapped[str] = mapped_column(Text, nullable=False, default="")
    inputs: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ComparisonResultRow(Base):
    """A comparison across Fiscal years (historical) or Companies (peer):
    its subjects, their values and each pair's comparability verdict."""

    __tablename__ = "comparison_result"
    __table_args__ = (
        UniqueConstraint("session_id", "result_key", name="uq_comparison_result_key"),
        CheckConstraint("mode IN ('historical','peer')", name="ck_comparison_result_mode"),
        CheckConstraint("measure_kind IN ('concept','metric')",
                        name="ck_comparison_result_measure_kind"),
        Index("ix_comparison_result_session", "session_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("research_session.id", ondelete="CASCADE"), nullable=False
    )
    result_key: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_run.id", ondelete="SET NULL"), nullable=True
    )
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    measure_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    measure: Mapped[str] = mapped_column(String(64), nullable=False)
    comparable: Mapped[bool] = mapped_column(Boolean, nullable=False)
    subjects: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    values: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    verdicts: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ResearchReportRow(Base):
    """A Research report generated from one Research session: its structured
    body and the object keys of its exports. One per generating run."""

    __tablename__ = "research_report"
    __table_args__ = (
        CheckConstraint("status IN ('generating','ready','failed')",
                        name="ck_research_report_status"),
        CheckConstraint(
            "kind IN ('financial_analysis','multi_year_comparison',"
            "'management_discussion_summary','risk_summary','custom')",
            name="ck_research_report_kind"),
        Index("ix_research_report_session", "session_id", "created_at"),
        Index("ix_research_report_user", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("research_session.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_run.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="generating")
    body: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    exports: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AgentWriteRow(Base):
    """Every write an agent tool makes, keyed by (run, write key): a resumed
    step that repeats the call finds its earlier write instead of making a
    second (design §13.3)."""

    __tablename__ = "agent_write"
    __table_args__ = (PrimaryKeyConstraint("run_id", "write_key", name="pk_agent_write"),)

    run_id: Mapped[str] = mapped_column(
        ForeignKey("agent_run.id", ondelete="CASCADE"), nullable=False
    )
    write_key: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# --------------------------------------------------------------------------
# Audit events (UX7, #88, ADR-0018)
# --------------------------------------------------------------------------


class AuditEventRow(Base):
    """One append-only record of who did what, when -- written in the same
    transaction as the change it records (`audit_repository.record_audit`).
    A trigger refuses UPDATE and DELETE (migration 0027).

    Subjects are named, not referenced: a deleted Workspace or Report keeps
    its history, so only `user_id` is a foreign key. `source_table` /
    `source_id` are set only on rows the backfill copied from an older
    change table, and make re-running it a no-op."""

    __tablename__ = "audit_event"
    __table_args__ = (
        CheckConstraint("actor_kind IN ('user','agent','system')",
                        name="ck_audit_event_actor_kind"),
        CheckConstraint("path IN ('research','extraction','filings','schema','registry')",
                        name="ck_audit_event_path"),
        CheckConstraint("octet_length(details::text) <= 16384",
                        name="ck_audit_event_details_size"),
        UniqueConstraint("source_table", "source_id", name="uq_audit_event_source"),
        Index("ix_audit_event_user_occurred", "user_id", sql_text("occurred_at DESC")),
        Index("ix_audit_event_company_occurred", "company_id", "occurred_at"),
        Index("ix_audit_event_path_occurred", "path", "occurred_at"),
        Index("ix_audit_event_subject", "subject_type", "subject_id"),
        Index("ix_audit_event_occurred", sql_text("occurred_at DESC"), sql_text("id DESC")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # clock_timestamp(), not now(): two events in one transaction keep their order.
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )
    user_id: Mapped[str | None] = mapped_column(ForeignKey("app_user.id"), nullable=True)
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    path: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(40), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False)
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    request_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_table: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class _RegistryLifecycle:
    """Lifecycle columns shared by the two registries (migration 0034):
    `draft` -> `live` -> `retired`, at most one live and one draft per name."""

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    origin: Mapped[str] = mapped_column(String(12), nullable=False)
    code_revision: Mapped[str | None] = mapped_column(String(40), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True
    )
    approved_by: Mapped[str | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Set on create and on every in-place edit of a draft, so eval evidence
    # can be told stale when the draft changed after its eval; and when a
    # live row is retired (its retired-at, read by the spend cap).
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    eval_run_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    # Migration 0038: an IMPORTED version's full eval evidence ({id, verdict,
    # scores, versions}) from the environment that approved it -- that eval
    # run does not exist here, so `eval_run_id` stays NULL. NULL otherwise.
    promotion_evidence: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)


class PromptVersionRow(_RegistryLifecycle, Base):
    """One version of a prompt template (registry R1, spec sec 5.1)."""

    __tablename__ = "llm_prompt_version"
    __table_args__ = (
        UniqueConstraint("prompt_name", "version", name="uq_llm_prompt_version_name_version"),
        CheckConstraint("status IN ('draft','live','retired','discarded')",
                        name="ck_llm_prompt_version_status"),
        CheckConstraint("origin IN ('seed','screen','code','import')",
                        name="ck_llm_prompt_version_origin"),
        Index("uq_llm_prompt_version_one_live", "prompt_name", unique=True,
              postgresql_where=sql_text("status = 'live'")),
        Index("uq_llm_prompt_version_one_draft", "prompt_name", unique=True,
              postgresql_where=sql_text("status = 'draft'")),
    )

    prompt_name: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    hash: Mapped[str] = mapped_column(String(12), nullable=False)


class ModelConfigRow(_RegistryLifecycle, Base):
    """One version of an operation's model config (registry R1, spec sec 5.1)."""

    __tablename__ = "llm_model_config"
    __table_args__ = (
        UniqueConstraint("operation", "version", name="uq_llm_model_config_op_version"),
        CheckConstraint("status IN ('draft','live','retired','discarded')",
                        name="ck_llm_model_config_status"),
        CheckConstraint("origin IN ('seed','screen','code','import')",
                        name="ck_llm_model_config_origin"),
        Index("uq_llm_model_config_one_live", "operation", unique=True,
              postgresql_where=sql_text("status = 'live'")),
        Index("uq_llm_model_config_one_draft", "operation", unique=True,
              postgresql_where=sql_text("status = 'draft'")),
    )

    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    deployment: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    temperature: Mapped[float] = mapped_column(Float, nullable=False)
    input_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    output_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)


class LlmEvalRun(Base):
    """One eval of a registry draft (registry R4, spec sec 5.4; migration
    0035): the draft, the exact versions both sides ran (`versions`), what
    was run (`plan`), the outcome and its spend.

    `status`: `queued` -> `running` -> `passed` | `failed`. `failed` is a
    regression (`verdict` says which) or an eval that could not run
    (`verdict` NULL, `error` says why -- e.g. "live side degraded")."""

    __tablename__ = "llm_eval_run"
    __table_args__ = (
        CheckConstraint("kind IN ('prompt','model')", name="ck_llm_eval_run_kind"),
        CheckConstraint("status IN ('queued','running','passed','failed')",
                        name="ck_llm_eval_run_status"),
        Index("ix_llm_eval_run_draft_created", "draft_row_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    draft_row_id: Mapped[str] = mapped_column(UUID(as_uuid=False), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    versions: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    plan: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    verdict: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    scores: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    include_judge: Mapped[bool] = mapped_column(nullable=False, server_default=false())
    estimate_inr: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    cost_inr: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    report_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    api_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("api_job.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[str | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
