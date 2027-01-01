"""Circuit breakers shared by all workers (ticket #219)

`service_health` -- whether each outside service is away, since when, and which step is
trying it now; a service has no row until it fails. `stage_run.owed_since` -- when a
step was first due that could not start then, or whose attempt an outage ended. Additive.

Revision ID: 0043
Revises: 0042
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "service_health",
        sa.Column("service", sa.String(32), primary_key=True),
        sa.Column("state", sa.String(16), server_default="closed", nullable=False),
        sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cooldown_seconds", sa.Float(), nullable=True),
        sa.Column("unavailable_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("test_step_id", sa.String(36), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "state IN ('closed','open','testing')", name="ck_service_health_state"),
    )
    op.add_column(
        "stage_run", sa.Column("owed_since", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("stage_run", "owed_since")
    op.drop_table("service_health")
