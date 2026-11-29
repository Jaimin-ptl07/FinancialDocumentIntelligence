"""Research sessions, Findings, Evidence snapshots, saved Metric and comparison
results, Research reports; agents' idempotent writes (S8)

ADR-0013.

* `research_session` -- a saved investigation, owned by its Invitee;
  optionally about one Company and attached to one Conversation (at most one
  session per Conversation), whose later answers extend it.
* `research_finding` -- one Finding: its Claims (`json`, replayed to models as
  memory), status, Concepts and Fiscal years; unique per (session, key) so a
  resumed run saves it once.
* `evidence_snapshot` -- an Evidence's text and location as found, with the
  Report version; unique per (session, Evidence id).
* `analytics_result` / `comparison_result` -- Metric results and comparisons
  kept with their inputs; unique per (session, result key).
* `research_report` -- a generated report's structured body and export keys;
  unique per generating run.
* `agent_write` -- every write an agent tool makes, keyed by (run, write key).
* `agent_run.research_session_id` -- where a run's Findings are saved.
* `api_job.kind` admits `research_report`; `llm_usage_event.source` admits the
  four new specialists.

Additive: no existing table loses a column or a row.

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

_OLD_SOURCES = (
    "source IN ('semantic_classify','fog_mapping','extract_document','ask_agent','eval_judge',"
    "'agent_supervisor','agent_research','agent_verification')"
)
_NEW_SOURCES = (
    "source IN ('semantic_classify','fog_mapping','extract_document','ask_agent','eval_judge',"
    "'agent_supervisor','agent_research','agent_verification','agent_extraction',"
    "'agent_analytics','agent_comparison','agent_reporting')"
)
_OLD_KINDS = "kind IN ('ask','extract','factsheet','eval','extraction')"
_NEW_KINDS = "kind IN ('ask','extract','factsheet','eval','extraction','research_report')"


def _ts(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(),
                     nullable=False)


def _session_fk(table: str) -> sa.Column:
    return sa.Column("session_id", sa.String(36),
                     sa.ForeignKey("research_session.id", name=f"fk_{table}_session_id",
                                   ondelete="CASCADE"),
                     nullable=False)


def _run_fk(table: str) -> sa.Column:
    return sa.Column("run_id", sa.String(36),
                     sa.ForeignKey("agent_run.id", name=f"fk_{table}_run_id",
                                   ondelete="SET NULL"),
                     nullable=True)


def upgrade() -> None:
    op.create_table(
        "research_session",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36),
                  sa.ForeignKey("app_user.id", name="fk_research_session_user_id"),
                  nullable=False),
        sa.Column("company_id", sa.String(36),
                  sa.ForeignKey("company.id", name="fk_research_session_company_id",
                                ondelete="SET NULL"), nullable=True),
        sa.Column("conversation_id", sa.String(36),
                  sa.ForeignKey("conversation.id", name="fk_research_session_conversation_id",
                                ondelete="SET NULL"), nullable=True),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        _ts("created_at"),
        _ts("updated_at"),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 200", name="ck_research_session_title"),
        sa.CheckConstraint("status IN ('active','archived')", name="ck_research_session_status"),
    )
    op.create_index("ix_research_session_user_updated", "research_session",
                    ["user_id", "updated_at"])
    op.create_index("ix_research_session_company", "research_session", ["company_id"])
    op.create_index("uq_research_session_conversation", "research_session",
                    ["conversation_id"], unique=True,
                    postgresql_where=sa.text("conversation_id IS NOT NULL"))

    op.create_table(
        "research_finding",
        sa.Column("id", sa.String(36), primary_key=True),
        _session_fk("research_finding"),
        sa.Column("finding_key", sa.String(128), nullable=False),
        _run_fk("research_finding"),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("claims", sa.JSON, nullable=False),
        sa.Column("concepts", sa.JSON, nullable=False),
        sa.Column("fiscal_years", sa.JSON, nullable=False),
        sa.Column("evidence_ids", sa.JSON, nullable=False),
        _ts("created_at"),
        sa.UniqueConstraint("session_id", "finding_key", name="uq_research_finding_key"),
        sa.CheckConstraint("status IN ('verified','partially_verified','not_verified')",
                           name="ck_research_finding_status"),
        sa.CheckConstraint(
            "type IN ('figures','explanation','analysis','comparison','extraction')",
            name="ck_research_finding_type"),
    )
    op.create_index("ix_research_finding_session_created", "research_finding",
                    ["session_id", "created_at"])

    op.create_table(
        "evidence_snapshot",
        sa.Column("id", sa.String(36), primary_key=True),
        _session_fk("evidence_snapshot"),
        sa.Column("evidence_id", sa.Text, nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("doc_id", sa.String(36), nullable=True),
        sa.Column("doc_key", sa.Text, nullable=True),
        sa.Column("report_version", sa.Integer, nullable=True),
        sa.Column("company_id", sa.String(36), nullable=True),
        sa.Column("fiscal_year", sa.String(16), nullable=True),
        sa.Column("page", sa.Integer, nullable=True),
        sa.Column("section", sa.Text, nullable=True),
        sa.Column("basis", sa.String(16), nullable=True),
        sa.Column("location", JSONB, nullable=False, server_default="{}"),
        sa.Column("content", sa.Text, nullable=False, server_default=""),
        sa.Column("found", sa.Boolean, nullable=False, server_default=sa.true()),
        _ts("created_at"),
        sa.UniqueConstraint("session_id", "evidence_id", name="uq_evidence_snapshot"),
    )

    op.create_table(
        "analytics_result",
        sa.Column("id", sa.String(36), primary_key=True),
        _session_fk("analytics_result"),
        sa.Column("result_key", sa.String(64), nullable=False),
        _run_fk("analytics_result"),
        sa.Column("metric", sa.String(64), nullable=False),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("fiscal_year", sa.String(16), nullable=False),
        sa.Column("basis", sa.String(16), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("value", sa.Text, nullable=True),
        sa.Column("unit", sa.String(32), nullable=False, server_default=""),
        sa.Column("formula", sa.Text, nullable=False, server_default=""),
        sa.Column("inputs", JSONB, nullable=False, server_default="[]"),
        sa.Column("reasons", JSONB, nullable=False, server_default="[]"),
        sa.Column("warnings", JSONB, nullable=False, server_default="[]"),
        _ts("created_at"),
        sa.UniqueConstraint("session_id", "result_key", name="uq_analytics_result_key"),
    )
    op.create_index("ix_analytics_result_session", "analytics_result", ["session_id"])

    op.create_table(
        "comparison_result",
        sa.Column("id", sa.String(36), primary_key=True),
        _session_fk("comparison_result"),
        sa.Column("result_key", sa.String(64), nullable=False),
        _run_fk("comparison_result"),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("measure_kind", sa.String(16), nullable=False),
        sa.Column("measure", sa.String(64), nullable=False),
        sa.Column("comparable", sa.Boolean, nullable=False),
        sa.Column("subjects", JSONB, nullable=False),
        sa.Column("values", JSONB, nullable=False),
        sa.Column("verdicts", JSONB, nullable=False),
        sa.Column("reasons", JSONB, nullable=False, server_default="[]"),
        _ts("created_at"),
        sa.UniqueConstraint("session_id", "result_key", name="uq_comparison_result_key"),
        sa.CheckConstraint("mode IN ('historical','peer')", name="ck_comparison_result_mode"),
        sa.CheckConstraint("measure_kind IN ('concept','metric')",
                           name="ck_comparison_result_measure_kind"),
    )
    op.create_index("ix_comparison_result_session", "comparison_result", ["session_id"])

    op.create_table(
        "research_report",
        sa.Column("id", sa.String(36), primary_key=True),
        _session_fk("research_report"),
        sa.Column("user_id", sa.String(36),
                  sa.ForeignKey("app_user.id", name="fk_research_report_user_id"),
                  nullable=False),
        sa.Column("run_id", sa.String(36),
                  sa.ForeignKey("agent_run.id", name="fk_research_report_run_id",
                                ondelete="SET NULL"), nullable=True, unique=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("instructions", sa.Text, nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="generating"),
        sa.Column("body", sa.JSON, nullable=True),
        sa.Column("exports", JSONB, nullable=False, server_default="{}"),
        sa.Column("error", sa.Text, nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.CheckConstraint("status IN ('generating','ready','failed')",
                           name="ck_research_report_status"),
        sa.CheckConstraint(
            "kind IN ('financial_analysis','multi_year_comparison',"
            "'management_discussion_summary','risk_summary','custom')",
            name="ck_research_report_kind"),
    )
    op.create_index("ix_research_report_session", "research_report",
                    ["session_id", "created_at"])
    op.create_index("ix_research_report_user", "research_report", ["user_id", "created_at"])

    op.create_table(
        "agent_write",
        sa.Column("run_id", sa.String(36),
                  sa.ForeignKey("agent_run.id", name="fk_agent_write_run_id",
                                ondelete="CASCADE"), nullable=False),
        sa.Column("write_key", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("target_id", sa.String(64), nullable=False),
        sa.Column("detail", JSONB, nullable=False, server_default="{}"),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("run_id", "write_key", name="pk_agent_write"),
    )

    op.add_column("agent_run", sa.Column(
        "research_session_id", sa.String(36),
        sa.ForeignKey("research_session.id", name="fk_agent_run_research_session_id",
                      ondelete="SET NULL"),
        nullable=True))
    op.create_index("ix_agent_run_research_session_id", "agent_run", ["research_session_id"])

    op.drop_constraint("ck_api_job_kind", "api_job", type_="check")
    op.create_check_constraint("ck_api_job_kind", "api_job", _NEW_KINDS)
    op.drop_constraint("ck_llm_usage_event_source", "llm_usage_event", type_="check")
    op.create_check_constraint("ck_llm_usage_event_source", "llm_usage_event", _NEW_SOURCES)


def downgrade() -> None:
    op.execute("DELETE FROM llm_usage_event WHERE source IN ('agent_extraction',"
               "'agent_analytics','agent_comparison','agent_reporting')")
    op.drop_constraint("ck_llm_usage_event_source", "llm_usage_event", type_="check")
    op.create_check_constraint("ck_llm_usage_event_source", "llm_usage_event", _OLD_SOURCES)
    op.execute("DELETE FROM api_job WHERE kind = 'research_report'")
    op.drop_constraint("ck_api_job_kind", "api_job", type_="check")
    op.create_check_constraint("ck_api_job_kind", "api_job", _OLD_KINDS)
    op.drop_index("ix_agent_run_research_session_id", table_name="agent_run")
    op.drop_column("agent_run", "research_session_id")
    op.drop_table("agent_write")
    for table, indexes in (
        ("research_report", ("ix_research_report_session", "ix_research_report_user")),
        ("comparison_result", ("ix_comparison_result_session",)),
        ("analytics_result", ("ix_analytics_result_session",)),
        ("evidence_snapshot", ()),
        ("research_finding", ("ix_research_finding_session_created",)),
        ("research_session", ("ix_research_session_user_updated",
                              "ix_research_session_company",
                              "uq_research_session_conversation")),
    ):
        for index in indexes:
            op.drop_index(index, table_name=table)
        op.drop_table(table)
