"""Agents' ORM models: the agent runtime's application record of each Agent run
(S6, migration 0021, ADR-0008: runs, their Agent tasks, Run events, Approvals and
tool invocations) and Conversations (S7, migration 0022, ADR-0011). Cut out of
`fdi.platform.db.models`; timestamps are server-side."""

from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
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
