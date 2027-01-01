"""Requests that start work can be sent again (ticket #231)

`idempotency_key`: the answer to a request that carried an `Idempotency-Key`, kept for 24
hours. Additive: the release before does not read it. Downgrade drops the saved answers, so a
request that is sent again across it starts its work a second time.

Revision ID: 0048
Revises: 0047
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "idempotency_key",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("app_user.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("route", sa.String(100), primary_key=True),
        sa.Column("key", sa.String(128), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        # Not JSONB: it can hold what a person typed, and JSONB rejects \u0000.
        sa.Column("body", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )


def downgrade() -> None:
    op.drop_table("idempotency_key")
