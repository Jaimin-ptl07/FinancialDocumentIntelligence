"""Usage's ORM models: the usage ledgers (`ocr_usage_event`, `llm_usage_event`), what the
costing reads, the daily spend cap and the spend alert sum. And the daily quota counters
(`daily_quota`)."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


class OcrUsageEvent(Base):
    """One PDF that Azure Document Intelligence was sent. Its id is that of its
    `ocr_operation`, so a charge is counted once. OCR only ever runs inside a step of one
    document: `doc_id` and `stage_run_id` are None once that Report is deleted. Costing feature
    (docs/superpowers/specs/2026-07-28-costing-feature-design.md); INR cost is computed at read
    time from `page_count`, never stored here."""

    __tablename__ = "ocr_usage_event"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str | None] = mapped_column(
        ForeignKey("document.id"), index=True, nullable=True
    )
    stage_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("stage_run.id"), index=True, nullable=True
    )
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    page_count: Mapped[int] = mapped_column(nullable=False)
    azure_model: Mapped[str] = mapped_column(String(64), nullable=False)
    duration_ms: Mapped[int] = mapped_column(nullable=False)
    # No result came of it: Azure may have charged, and `page_count` is an estimate.
    uncertain: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DailyQuotaCount(Base):
    """The units one Invitee has spent of one daily quota (`bucket`) in the
    window starting at `window_start`. Rows are short-lived: the relay purges
    windows older than a week."""

    __tablename__ = "daily_quota"

    bucket: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)


class LlmUsageEvent(Base):
    """One real Azure OpenAI chat.completions.create() call, across all
    four call sites (semantic classification, FOG concept mapping, schema-
    driven extraction, the /ask agent loop). `doc_id`/`stage_run_id` are
    nullable: `/ask` is corpus-wide (doc_id NULL), and both `/ask` and
    field extraction run OUTSIDE run_stage entirely (stage_run_id NULL)
    -- only the `semantic` and `fog_mapping` stages' calls carry a real
    stage_run_id. Both are also NULL once the Report is deleted. Costing feature
    (docs/superpowers/specs/2026-07-28-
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
        # What the daily spend cap sums (migration 0026).
        Index("ix_llm_usage_event_user_created", "user_id", "created_at"),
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
