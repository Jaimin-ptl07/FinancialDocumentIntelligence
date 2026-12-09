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
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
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
# The agent runtime (S6, migration 0021, ADR-0008). The application record
# of each Agent run; its graph state lives only in LangGraph's checkpoints.
# --------------------------------------------------------------------------


class AgentRunRow(Base):
    """One execution of one Invitee request. Status vocabulary:
    `fdi.modules.agents.domain.runtime.RunStatus`."""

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
