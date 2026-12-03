"""Prompt and model registry tables (LLMOps Phase 2 R1, #117; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.1)

Two independent registries, each a version history per name:

* `llm_prompt_version` -- one row per (prompt_name, version): the template
  text, its `prompt_hash`, and a lifecycle `status` (`draft` | `live` |
  `retired` | `discarded`; a discarded draft is kept so its number is never
  reused) with its `origin` (`seed` | `screen` | `code` | `import`).
* `llm_model_config` -- the same lifecycle per `operation`, carrying the
  Azure `deployment`, the `model` family, `temperature` and the USD / M-token
  prices (NULL when unknown; approval refuses that, a later task).

At most one `live` and at most one `draft` per name / operation, enforced by
partial unique indexes -- the database, not the caller, refuses a second.
`approved_by` / `created_by` reference `app_user` (ON DELETE SET NULL, the
history outlives the account); `eval_run_id` is a plain uuid (the gating eval
is a later table).

`llm_usage_event` gains `model_config_version` (which model-config version
served the call) and `cost_usd` (the call's cost when priced), both nullable
so every older row stays valid.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

_STATUS = "status IN ('draft','live','retired','discarded')"
_ORIGIN = "origin IN ('seed','screen','code','import')"


def _lifecycle_columns(table: str) -> list[sa.Column]:
    return [
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("origin", sa.String(12), nullable=False),
        sa.Column("code_revision", sa.String(40), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(36), sa.ForeignKey(
            "app_user.id", name=f"fk_{table}_created_by", ondelete="SET NULL"),
            nullable=True),
        sa.Column("approved_by", sa.String(36), sa.ForeignKey(
            "app_user.id", name=f"fk_{table}_approved_by", ondelete="SET NULL"),
            nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("eval_run_id", UUID(as_uuid=False), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "llm_prompt_version",
        sa.Column("id", UUID(as_uuid=False), primary_key=True),
        sa.Column("prompt_name", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("hash", sa.String(12), nullable=False),
        *_lifecycle_columns("llm_prompt_version"),
        sa.UniqueConstraint("prompt_name", "version", name="uq_llm_prompt_version_name_version"),
        sa.CheckConstraint(_STATUS, name="ck_llm_prompt_version_status"),
        sa.CheckConstraint(_ORIGIN, name="ck_llm_prompt_version_origin"),
    )
    op.create_index("uq_llm_prompt_version_one_live", "llm_prompt_version", ["prompt_name"],
                    unique=True, postgresql_where=sa.text("status = 'live'"))
    op.create_index("uq_llm_prompt_version_one_draft", "llm_prompt_version", ["prompt_name"],
                    unique=True, postgresql_where=sa.text("status = 'draft'"))

    op.create_table(
        "llm_model_config",
        sa.Column("id", UUID(as_uuid=False), primary_key=True),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("deployment", sa.String(64), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("temperature", sa.Float(), nullable=False),
        sa.Column("input_usd_per_mtok", sa.Numeric(10, 4), nullable=True),
        sa.Column("output_usd_per_mtok", sa.Numeric(10, 4), nullable=True),
        *_lifecycle_columns("llm_model_config"),
        sa.UniqueConstraint("operation", "version", name="uq_llm_model_config_op_version"),
        sa.CheckConstraint(_STATUS, name="ck_llm_model_config_status"),
        sa.CheckConstraint(_ORIGIN, name="ck_llm_model_config_origin"),
    )
    op.create_index("uq_llm_model_config_one_live", "llm_model_config", ["operation"],
                    unique=True, postgresql_where=sa.text("status = 'live'"))
    op.create_index("uq_llm_model_config_one_draft", "llm_model_config", ["operation"],
                    unique=True, postgresql_where=sa.text("status = 'draft'"))

    op.add_column("llm_usage_event", sa.Column("model_config_version", sa.Integer(),
                                               nullable=True))
    op.add_column("llm_usage_event", sa.Column("cost_usd", sa.Numeric(14, 8), nullable=True))


def downgrade() -> None:
    op.drop_column("llm_usage_event", "cost_usd")
    op.drop_column("llm_usage_event", "model_config_version")
    op.drop_index("uq_llm_model_config_one_draft", table_name="llm_model_config")
    op.drop_index("uq_llm_model_config_one_live", table_name="llm_model_config")
    op.drop_table("llm_model_config")
    op.drop_index("uq_llm_prompt_version_one_draft", table_name="llm_prompt_version")
    op.drop_index("uq_llm_prompt_version_one_live", table_name="llm_prompt_version")
    op.drop_table("llm_prompt_version")
