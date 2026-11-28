"""Conversations and their messages; what each Agent run was made with (S7)

ADR-0011 / ADR-0012.

* `conversation` -- an Invitee's thread of questions, optionally about one
  Company. Owned by the Invitee; nobody else may read it.
* `conversation_message` -- one question or answer, in order (`seq`). An
  answer carries its Claims (verified and not), citations and scope.
  Claims are `json`, not `jsonb`: a follow-up run's memory replays them to
  the model, and jsonb would reorder their keys.
* `agent_run.conversation_id` gains the foreign key S6 deferred (ON DELETE
  SET NULL: deleting a Conversation keeps its runs as audit).
* `agent_run.versions` -- the prompt versions and model(s) the run used, so
  an S1 result is attributable to exactly what produced it.
* `llm_usage_event.source` admits the agents' own sources --
  `agent_supervisor`, `agent_research`, `agent_verification` -- so a run's
  spend is attributable per specialist.

Additive: no existing table loses a column or a row.

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


_OLD_SOURCES = (
    "source IN ('semantic_classify','fog_mapping','extract_document','ask_agent','eval_judge')"
)
_NEW_SOURCES = (
    "source IN ('semantic_classify','fog_mapping','extract_document','ask_agent','eval_judge',"
    "'agent_supervisor','agent_research','agent_verification')"
)


def _ts(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True),
        server_default=None if nullable else sa.func.now(), nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "conversation",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36),
                  sa.ForeignKey("app_user.id", name="fk_conversation_user_id"), nullable=False),
        sa.Column("company_id", sa.String(36),
                  sa.ForeignKey("company.id", name="fk_conversation_company_id",
                                ondelete="SET NULL"),
                  nullable=True),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("last_seq", sa.Integer, nullable=False, server_default="0"),
        _ts("created_at"),
        _ts("updated_at"),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 200", name="ck_conversation_title"),
    )
    op.create_index("ix_conversation_user_updated", "conversation", ["user_id", "updated_at"])

    op.create_table(
        "conversation_message",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36),
                  sa.ForeignKey("conversation.id", name="fk_conversation_message_conversation_id",
                                ondelete="CASCADE"),
                  nullable=False),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("run_id", sa.String(36),
                  sa.ForeignKey("agent_run.id", name="fk_conversation_message_run_id",
                                ondelete="SET NULL"),
                  nullable=True),
        sa.Column("claims", sa.JSON, nullable=True),
        sa.Column("not_verified", sa.JSON, nullable=True),
        sa.Column("citations", sa.JSON, nullable=True),
        sa.Column("scope", sa.JSON, nullable=True),
        _ts("created_at"),
        sa.UniqueConstraint("conversation_id", "seq", name="uq_conversation_message_seq"),
        sa.CheckConstraint("role IN ('user','assistant')", name="ck_conversation_message_role"),
        sa.CheckConstraint(
            "kind IN ('question','answer','clarification','refusal','failure')",
            name="ck_conversation_message_kind"),
    )
    op.create_index("ix_conversation_message_run_id", "conversation_message", ["run_id"])

    op.create_foreign_key(
        "fk_agent_run_conversation_id", "agent_run", "conversation",
        ["conversation_id"], ["id"], ondelete="SET NULL",
    )
    op.create_index("ix_agent_run_conversation_id", "agent_run", ["conversation_id"])
    op.add_column("agent_run", sa.Column("versions", sa.JSON, nullable=True))
    op.drop_constraint("ck_llm_usage_event_source", "llm_usage_event", type_="check")
    op.create_check_constraint("ck_llm_usage_event_source", "llm_usage_event", _NEW_SOURCES)


def downgrade() -> None:
    # Rows under the new sources would fail the old constraint.
    op.execute("DELETE FROM llm_usage_event WHERE source LIKE 'agent\\_%'")
    op.drop_constraint("ck_llm_usage_event_source", "llm_usage_event", type_="check")
    op.create_check_constraint("ck_llm_usage_event_source", "llm_usage_event", _OLD_SOURCES)
    op.drop_column("agent_run", "versions")
    op.drop_index("ix_agent_run_conversation_id", table_name="agent_run")
    op.drop_constraint("fk_agent_run_conversation_id", "agent_run", type_="foreignkey")
    op.drop_index("ix_conversation_message_run_id", table_name="conversation_message")
    op.drop_table("conversation_message")
    op.drop_index("ix_conversation_user_updated", table_name="conversation")
    op.drop_table("conversation")
