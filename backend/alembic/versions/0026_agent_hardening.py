"""Who spent each model call, how many attempts it took; a run's trace parent
and its summarised activity (S10)

* `llm_usage_event.user_id` -- the Invitee the call was spent for, so the
  per-Invitee daily spend cap is one indexed sum. Backfilled from the row's
  Agent run, else its API job. Calls made for nobody (pipeline stages) stay
  NULL.
* `llm_usage_event.attempts` -- how many requests the model-call policy made
  for the call (1 unless a transient failure was retried).
* `agent_run.trace_parent` -- the W3C traceparent of the request that
  submitted the run, so the worker's spans join that request's trace whoever
  publishes the message (ADR-0014).
* `agent_run.activity_summary` / `activity_summarised_at` -- what a run's
  events and tool audit said, kept after retention deletes them.

Additive: no existing table loses a column or a row.

S10 is stacked on S8 (0024); S9 owns 0025. If S9 merges first, this
revision's down_revision becomes "0025" at merge.

Revision ID: 0026
Revises: 0024
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("llm_usage_event", sa.Column(
        "user_id", sa.String(36),
        sa.ForeignKey("app_user.id", name="fk_llm_usage_event_user_id", ondelete="SET NULL"),
        nullable=True))
    op.add_column("llm_usage_event", sa.Column(
        "attempts", sa.Integer(), server_default="1", nullable=False))
    op.create_index("ix_llm_usage_event_user_created", "llm_usage_event",
                    ["user_id", "created_at"])
    op.execute("""
        UPDATE llm_usage_event e SET user_id = r.user_id
        FROM agent_run r WHERE e.agent_run_id = r.id AND e.user_id IS NULL
    """)
    op.execute("""
        UPDATE llm_usage_event e SET user_id = j.user_id
        FROM api_job j WHERE e.api_job_id = j.id AND e.user_id IS NULL
    """)
    op.add_column("agent_run", sa.Column("trace_parent", sa.String(64), nullable=True))
    op.add_column("agent_run", sa.Column("activity_summary", sa.JSON(), nullable=True))
    op.add_column("agent_run", sa.Column("activity_summarised_at",
                                         sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_run", "activity_summarised_at")
    op.drop_column("agent_run", "activity_summary")
    op.drop_column("agent_run", "trace_parent")
    op.drop_index("ix_llm_usage_event_user_created", table_name="llm_usage_event")
    op.drop_column("llm_usage_event", "attempts")
    op.drop_column("llm_usage_event", "user_id")
