"""Daily quotas move from Redis to Postgres (ticket #230)

`daily_quota` -- the units one Invitee has spent of one quota in one window, so
uploads and questions no longer need Redis. Counters start again at deploy:
what Redis holds is not copied. Additive.

Revision ID: 0042
Revises: 0041
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "daily_quota",
        sa.Column("bucket", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.String(36), primary_key=True),
        sa.Column("window_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("daily_quota")
