"""ORM models. Timestamps are server-side: the DB clock is the single source of
truth, and this keeps wall-clock out of artifact bodies (Global Constraint 6)."""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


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
