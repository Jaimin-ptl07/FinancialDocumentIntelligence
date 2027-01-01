"""Processing runs, and steps that can be queued and leased (E2, issue #15; spec
docs/superpowers/specs/2026-12-31-reliable-report-processing-design.md sec 4.1)

`processing_run` -- one request to process a Report. At most one is open per
Report (`uq_processing_run_open`).

`stage_run` -- gains its Processing run and what a lease, a retry and a gap need.
`input_hash` and `stage_version` become nullable: a queued step has neither until
a worker claims it. `uq_stage_run_open` allows one open row per Report and step,
counting only rows that belong to a Processing run, so rows the earlier version
writes never collide with it.

Existing `running` rows were left by lost workers and are closed as `interrupted`.
Stop the workers first: a step running during the upgrade would be marked too. No
Report gets a Processing run, so nothing is processed again.

Additive: the earlier version runs on this schema. Downgrade drops
`processing_run`, and with it the history of every Processing run and its recorded
cost. It keeps the `stage_run` rows: steps still open become `failed`, and steps
that were never claimed get an empty hash and version 0 to satisfy the restored
NOT NULL.

Revision ID: 0041
Revises: 0040
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "processing_run",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("doc_id", sa.String(36),
                  sa.ForeignKey("document.id", ondelete="SET NULL"), nullable=True),
        sa.Column("filename", sa.Text(), nullable=True),
        sa.Column("requested_by", sa.String(36), sa.ForeignKey("app_user.id"), nullable=True),
        sa.Column("from_stage", sa.String(64), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
        sa.Column("requested_steps", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("retry_of", sa.String(36), sa.ForeignKey("processing_run.id"), nullable=True),
        sa.Column("correlation_id", sa.String(36), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(16), nullable=True),
        sa.Column("gaps", sa.JSON(), nullable=True),
        sa.Column("cost_inr", sa.Numeric(12, 4), nullable=False, server_default="0"),
        sa.CheckConstraint("outcome IN ('complete','with_gaps','stopped','cancelled')",
                           name="ck_processing_run_outcome"),
        sa.CheckConstraint("(finished_at IS NULL) = (outcome IS NULL)",
                           name="ck_processing_run_finished"),
    )
    op.create_index("ix_processing_run_doc_id", "processing_run", ["doc_id"])
    op.create_index("uq_processing_run_open", "processing_run", ["doc_id"], unique=True,
                    postgresql_where=sa.text("finished_at IS NULL"))

    op.alter_column("stage_run", "stage_version", existing_type=sa.Integer(), nullable=True)
    op.alter_column("stage_run", "input_hash", existing_type=sa.String(64), nullable=True)
    for column in (
        sa.Column("processing_run_id", sa.String(36),
                  sa.ForeignKey("processing_run.id"), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.String(36), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_kind", sa.String(32), nullable=True),
        sa.Column("gaps", sa.JSON(), nullable=True),
        sa.Column("rerun_requested", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
    ):
        op.add_column("stage_run", column)
    op.create_index("ix_stage_run_processing_run_id", "stage_run", ["processing_run_id"])
    op.create_index(
        "uq_stage_run_open", "stage_run", ["doc_id", "stage_name"], unique=True,
        postgresql_where=sa.text(
            "status IN ('queued','running') AND processing_run_id IS NOT NULL"),
    )

    op.execute("UPDATE stage_run SET status = 'failed', error_kind = 'interrupted' "
               "WHERE status = 'running'")


def downgrade() -> None:
    op.execute("UPDATE stage_run SET status = 'failed' "
               "WHERE status IN ('queued','running') AND processing_run_id IS NOT NULL")
    op.execute("UPDATE stage_run SET stage_version = coalesce(stage_version, 0), "
               "input_hash = coalesce(input_hash, '') "
               "WHERE stage_version IS NULL OR input_hash IS NULL")
    op.drop_index("uq_stage_run_open", table_name="stage_run")
    op.drop_index("ix_stage_run_processing_run_id", table_name="stage_run")
    for name in ("rerun_requested", "gaps", "error_kind", "heartbeat_at", "lease_token",
                 "started_at", "dispatched_at", "available_at", "attempt", "processing_run_id"):
        op.drop_column("stage_run", name)
    op.alter_column("stage_run", "input_hash", existing_type=sa.String(64), nullable=False)
    op.alter_column("stage_run", "stage_version", existing_type=sa.Integer(), nullable=False)
    op.drop_table("processing_run")
