"""Promoted versions keep their eval evidence (LlmOps Phase 2 R5, #121; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.8)

`promotion_evidence` (jsonb, nullable) on `llm_prompt_version` and
`llm_model_config`: the full eval evidence block (eval id, verdict, scores,
versions) a version was approved on in ANOTHER environment, stored by
`fdi-agent registry-import`. The local eval run does not exist where the
version was imported, so its `eval_run_id` stays NULL and this is the record.
Downgrade drops the columns (the Audit events keep a summary).

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None

_TABLES = ("llm_prompt_version", "llm_model_config")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("promotion_evidence", JSONB(), nullable=True))


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "promotion_evidence")
