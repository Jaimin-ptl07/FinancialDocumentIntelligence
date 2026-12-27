"""Corrections that Atlas has to allow (ADR-0029)

`value_correction` -- an Invitee's request to correct an Extracted value, kept
until Atlas allows or refuses it. Applying it adds the `value_review` row and
sets `review_id` here in ONE transaction, so this row also proves whether the
correction happened.

Only used when FDI_ATLAS_ENDPOINT is set. Additive.

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "value_correction",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("read_id", sa.String(36),
                  sa.ForeignKey("field_read.id", ondelete="CASCADE"), nullable=False),
        sa.Column("base_review_id", sa.String(36), nullable=True),
        sa.Column("value", JSONB(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("app_user.id"), nullable=False),
        sa.Column("request", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="waiting"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("epoch", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("action_id", sa.String(36), nullable=True),
        sa.Column("review_id", sa.String(36),
                  sa.ForeignKey("value_review.id", ondelete="CASCADE"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('waiting','applied','refused')",
                           name="ck_value_correction_status"),
        sa.CheckConstraint("(status = 'applied') = (review_id IS NOT NULL)",
                           name="ck_value_correction_applied"),
    )
    op.create_index("ix_value_correction_read_created", "value_correction",
                    ["read_id", "created_at"])
    op.create_index("uq_value_correction_waiting", "value_correction", ["read_id"],
                    unique=True, postgresql_where=sa.text("status = 'waiting'"))


def downgrade() -> None:
    op.drop_table("value_correction")
