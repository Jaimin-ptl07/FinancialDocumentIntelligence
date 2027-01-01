"""Every paid model answer is saved as it arrives (ticket #220)

`paid_answer` -- one answer of a model to one request a step made for a Report, so a step
that is tried again asks only what it has no answer for. Deleted with its Report. `answer`
is JSON, not JSONB, which refuses a NUL character. Additive; old Reports have none.

Revision ID: 0044
Revises: 0043
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "paid_answer",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("doc_id", sa.String(36),
                  sa.ForeignKey("document.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stage_name", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("answer", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.UniqueConstraint("doc_id", "stage_name", "request_hash", name="uq_paid_answer_request"),
    )


def downgrade() -> None:
    op.drop_table("paid_answer")
