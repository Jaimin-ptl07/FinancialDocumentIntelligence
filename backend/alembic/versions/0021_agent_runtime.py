"""Agent runs, their tasks, events, Approvals and tool audit; the outbox (S6)

ADR-0008 / ADR-0009 / ADR-0010. The application record of each Agent run
lives here; its graph state lives ONLY in LangGraph's checkpoint tables,
which are NOT Alembic's: they sit in their own `langgraph` schema and are
created by `fdi-agent setup-checkpoints`, a deploy step beside
`alembic upgrade head` (ADR-0009).

* `agent_run` -- one execution of one Invitee request: status, budget and
  usage, result, the lease a worker holds while it runs it, and the dispatch
  version that makes a duplicate delivery harmless.
* `agent_task` -- one piece of a run handed to one specialist.
* `agent_event` -- the run's timeline, gap-free per run (`seq`).
* `agent_approval` -- an Invitee's yes/no before a consequential write.
* `agent_tool_invocation` -- every tool call: validated arguments, outcome,
  duration. Unique per run x step x model call id, which is what lets a
  resumed step skip the calls it already made.
* `outbox_event` -- what must be published to the broker, written in the
  transaction that creates the run or job it names.

Also: `api_job` gains the same lease a run has (a duplicate or redelivered
job message no longer runs a job twice at once), and `llm_usage_event` gains
`agent_run_id`, so spend is attributable to the run that made it.

Additive: no existing table loses a column or a row.

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

RUN_STATUSES = (
    "'queued','running','awaiting_approval','completed','completed_partial','failed','cancelled'"
)
TASK_STATUSES = "'pending','running','completed','failed','cancelled','needs_review'"
APPROVAL_STATUSES = "'pending','approved','rejected','withdrawn'"
WRITE_CLASSES = "'read_only','controlled_write','consequential_write'"
INVOCATION_STATUSES = "'completed','failed','rejected'"


def _ts(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True),
        server_default=None if nullable else sa.func.now(), nullable=nullable,
    )


def _run_fk(table: str) -> sa.Column:
    return sa.Column(
        "run_id", sa.String(36),
        sa.ForeignKey("agent_run.id", name=f"fk_{table}_run_id", ondelete="CASCADE"),
        nullable=False,
    )


def upgrade() -> None:
    op.create_table(
        "agent_run",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36),
                  sa.ForeignKey("app_user.id", name="fk_agent_run_user_id"), nullable=False),
        sa.Column("company_id", sa.String(36),
                  sa.ForeignKey("company.id", name="fk_agent_run_company_id",
                                ondelete="SET NULL"),
                  nullable=True),
        # S7's conversation tables do not exist yet; the FK arrives with them.
        sa.Column("conversation_id", sa.String(36), nullable=True),
        sa.Column("api_job_id", sa.String(36),
                  sa.ForeignKey("api_job.id", name="fk_agent_run_api_job_id"),
                  nullable=True, unique=True),
        sa.Column("graph", sa.String(32), nullable=False),
        sa.Column("request", sa.Text, nullable=False),
        sa.Column("intent", sa.String(64), nullable=True),
        sa.Column("params", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("stop_reason", sa.String(32), nullable=True),
        sa.Column("plan", JSONB, nullable=True),
        sa.Column("budget", JSONB, nullable=False),
        sa.Column("steps", sa.Integer, nullable=False, server_default="0"),
        sa.Column("dispatches", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tool_calls", sa.Integer, nullable=False, server_default="0"),
        sa.Column("input_tokens", sa.Integer, nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer, nullable=False, server_default="0"),
        sa.Column("result", JSONB, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("correlation_id", sa.String(36), nullable=False),
        # Bumped by every (re)dispatch -- submit, Approval decided, resume.
        # A worker claims (id, dispatch_version); a stale message loses.
        sa.Column("dispatch_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("lease_token", sa.String(36), nullable=True),
        _ts("heartbeat_at", nullable=True),
        _ts("cancel_requested_at", nullable=True),
        sa.Column("last_event_seq", sa.Integer, nullable=False, server_default="0"),
        _ts("checkpoint_purged_at", nullable=True),
        _ts("created_at"),
        _ts("started_at", nullable=True),
        _ts("finished_at", nullable=True),
        _ts("updated_at"),
        sa.CheckConstraint(f"status IN ({RUN_STATUSES})", name="ck_agent_run_status"),
        sa.CheckConstraint("dispatch_version >= 1", name="ck_agent_run_dispatch_version"),
    )
    op.create_index("ix_agent_run_user_created", "agent_run", ["user_id", "created_at"])
    # The relay's stale-lease sweep and the retention purge both scan by status.
    op.create_index("ix_agent_run_status_heartbeat", "agent_run", ["status", "heartbeat_at"])

    op.create_table(
        "agent_task",
        sa.Column("id", sa.String(36), primary_key=True),
        _run_fk("agent_task"),
        sa.Column("specialist", sa.String(32), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("dependencies", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("tool_calls", sa.Integer, nullable=False, server_default="0"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("result_ref", sa.Text, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        _ts("created_at"),
        _ts("started_at", nullable=True),
        _ts("finished_at", nullable=True),
        sa.CheckConstraint(f"status IN ({TASK_STATUSES})", name="ck_agent_task_status"),
    )
    op.create_index("ix_agent_task_run_id", "agent_task", ["run_id"])

    op.create_table(
        "agent_event",
        _run_fk("agent_event"),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("payload", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("run_id", "seq", name="pk_agent_event"),
        sa.CheckConstraint("seq >= 1", name="ck_agent_event_seq"),
    )

    op.create_table(
        "agent_approval",
        sa.Column("id", sa.String(36), primary_key=True),
        _run_fk("agent_approval"),
        sa.Column("tool_call_key", sa.String(160), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("arguments_summary", sa.Text, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("decided_by", sa.String(36),
                  sa.ForeignKey("app_user.id", name="fk_agent_approval_decided_by"),
                  nullable=True),
        _ts("decided_at", nullable=True),
        _ts("created_at"),
        sa.UniqueConstraint("run_id", "tool_call_key", name="uq_agent_approval_call"),
        sa.CheckConstraint(f"status IN ({APPROVAL_STATUSES})", name="ck_agent_approval_status"),
    )

    op.create_table(
        "agent_tool_invocation",
        sa.Column("id", sa.String(36), primary_key=True),
        _run_fk("agent_tool_invocation"),
        sa.Column("task_id", sa.String(36),
                  sa.ForeignKey("agent_task.id", name="fk_agent_tool_invocation_task_id",
                                ondelete="CASCADE"),
                  nullable=True),
        sa.Column("step", sa.Integer, nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("tool_call_id", sa.String(128), nullable=False),
        sa.Column("tool", sa.String(64), nullable=False),
        sa.Column("write_class", sa.String(24), nullable=False),
        sa.Column("arguments", JSONB, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        # json, NOT jsonb: jsonb re-orders object keys, and the result is
        # replayed to the model as text on every later step -- it must come
        # back exactly as the tool returned it, or a resumed run (and `/ask`
        # on the runtime) would show the model a different conversation.
        sa.Column("result", sa.JSON, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("evidence_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer, nullable=False),
        _ts("created_at"),
        sa.UniqueConstraint("run_id", "step", "tool_call_id",
                            name="uq_agent_tool_invocation_call"),
        sa.CheckConstraint(f"write_class IN ({WRITE_CLASSES})",
                           name="ck_agent_tool_invocation_write_class"),
        sa.CheckConstraint(f"status IN ({INVOCATION_STATUSES})",
                           name="ck_agent_tool_invocation_status"),
    )

    op.create_table(
        "outbox_event",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("topic", sa.String(32), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        _ts("created_at"),
        _ts("published_at", nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text, nullable=True),
        _ts("available_at"),
        sa.CheckConstraint("topic IN ('agent_run','api_job')", name="ck_outbox_event_topic"),
    )
    # The relay reads only what is unsent; a partial index keeps that scan
    # proportional to the backlog, not to history.
    op.create_index(
        "ix_outbox_event_unsent", "outbox_event", ["available_at"],
        postgresql_where=sa.text("published_at IS NULL"),
    )

    op.add_column("api_job", sa.Column("lease_token", sa.String(36), nullable=True))
    op.add_column("api_job", _ts("heartbeat_at", nullable=True))

    op.add_column(
        "llm_usage_event",
        sa.Column(
            "agent_run_id", sa.String(36),
            sa.ForeignKey("agent_run.id", name="fk_llm_usage_event_agent_run_id"),
            nullable=True,
        ),
    )
    op.create_index("ix_llm_usage_event_agent_run_id", "llm_usage_event", ["agent_run_id"])


def downgrade() -> None:
    op.drop_index("ix_llm_usage_event_agent_run_id", table_name="llm_usage_event")
    op.drop_column("llm_usage_event", "agent_run_id")
    op.drop_column("api_job", "heartbeat_at")
    op.drop_column("api_job", "lease_token")
    op.drop_index("ix_outbox_event_unsent", table_name="outbox_event")
    op.drop_table("outbox_event")
    op.drop_table("agent_tool_invocation")
    op.drop_table("agent_approval")
    op.drop_table("agent_event")
    op.drop_index("ix_agent_task_run_id", table_name="agent_task")
    op.drop_table("agent_task")
    op.drop_index("ix_agent_run_status_heartbeat", table_name="agent_run")
    op.drop_index("ix_agent_run_user_created", table_name="agent_run")
    op.drop_table("agent_run")
