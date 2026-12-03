"""The eval gate's runs (LLMOps Phase 2 R4, #120; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.4)

`llm_eval_run` -- one row per eval of a registry draft: which draft
(`kind` prompt | model, `draft_row_id`), the exact versions both sides ran
(`versions`: live's and the draft's prompt and model versions for the
operation, the code revision and the draft's fingerprint), what was run
(`plan`), the outcome (`status`, `verdict`, `scores`, `error`), the optional
judge (`include_judge`), its spend (`estimate_inr` before, `cost_inr` after),
the Markdown report's store key and the `llm_eval` API job that ran it.

`api_job.kind` gains `llm_eval`: the job that runs an eval, and each of its
child Agent runs' jobs (the only runs whose `llm_overrides` are honoured).

`llm_usage_event.source` gains the `eval_` twins of every source an eval
child run or the FOG-mapping eval bills under, so eval spend is told apart
from product spend in the ledger (`eval_judge` already exists).

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

_OLD_KINDS = "kind IN ('ask','extract','factsheet','eval','extraction','research_report')"
_NEW_KINDS = ("kind IN ('ask','extract','factsheet','eval','extraction','research_report',"
              "'llm_eval')")
_BASE_SOURCES = (
    "'semantic_classify','fog_mapping','extract_document','ask_agent','eval_judge',"
    "'agent_supervisor','agent_research','agent_verification','agent_extraction',"
    "'agent_analytics','agent_comparison','agent_reporting'"
)
_EVAL_SOURCES = (
    "'eval_fog_mapping','eval_extract_document','eval_ask_agent','eval_agent_supervisor',"
    "'eval_agent_research','eval_agent_verification','eval_agent_extraction',"
    "'eval_agent_analytics','eval_agent_comparison','eval_agent_reporting'"
)
_OLD_SOURCES = f"source IN ({_BASE_SOURCES})"
_NEW_SOURCES = f"source IN ({_BASE_SOURCES},{_EVAL_SOURCES})"


def upgrade() -> None:
    op.create_table(
        "llm_eval_run",
        sa.Column("id", UUID(as_uuid=False), primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("draft_row_id", UUID(as_uuid=False), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("versions", JSONB, nullable=True),
        sa.Column("plan", JSONB, nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("verdict", JSONB, nullable=True),
        sa.Column("scores", JSONB, nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("include_judge", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("estimate_inr", sa.Numeric(14, 4), nullable=True),
        sa.Column("cost_inr", sa.Numeric(14, 4), nullable=True),
        sa.Column("report_key", sa.String(512), nullable=True),
        sa.Column("api_job_id", sa.String(36), sa.ForeignKey(
            "api_job.id", name="fk_llm_eval_run_api_job_id", ondelete="SET NULL"),
            nullable=True),
        sa.Column("created_by", sa.String(36), sa.ForeignKey(
            "app_user.id", name="fk_llm_eval_run_created_by", ondelete="SET NULL"),
            nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('prompt','model')", name="ck_llm_eval_run_kind"),
        sa.CheckConstraint("status IN ('queued','running','passed','failed')",
                           name="ck_llm_eval_run_status"),
    )
    op.create_index("ix_llm_eval_run_draft_created", "llm_eval_run",
                    ["draft_row_id", "created_at"])

    op.drop_constraint("ck_api_job_kind", "api_job", type_="check")
    op.create_check_constraint("ck_api_job_kind", "api_job", _NEW_KINDS)
    op.drop_constraint("ck_llm_usage_event_source", "llm_usage_event", type_="check")
    op.create_check_constraint("ck_llm_usage_event_source", "llm_usage_event", _NEW_SOURCES)


def downgrade() -> None:
    op.execute(f"DELETE FROM llm_usage_event WHERE source IN ({_EVAL_SOURCES})")
    op.drop_constraint("ck_llm_usage_event_source", "llm_usage_event", type_="check")
    op.create_check_constraint("ck_llm_usage_event_source", "llm_usage_event", _OLD_SOURCES)
    op.drop_index("ix_llm_eval_run_draft_created", table_name="llm_eval_run")
    op.drop_table("llm_eval_run")
    # The eval jobs go; unlink what references them first (the child runs,
    # and the eval judge's ledger rows, which keep their own source).
    for table in ("agent_run", "llm_usage_event"):
        op.execute(f"UPDATE {table} SET api_job_id = NULL WHERE api_job_id IN "
                   "(SELECT id FROM api_job WHERE kind = 'llm_eval')")
    op.execute("DELETE FROM api_job WHERE kind = 'llm_eval'")
    op.drop_constraint("ck_api_job_kind", "api_job", type_="check")
    op.create_check_constraint("ck_api_job_kind", "api_job", _OLD_KINDS)
