"""llmops' ORM models: the prompt and model registry's version histories (registry
R1, migration 0034) and the evals of their drafts (R4, migration 0035)."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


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
