"""Batches: Reports an admin has processed together (ticket #227)

`processing_batch`, and `processing_run.batch_id`, which is empty for an everyday request.
No row changes, and no Report is processed.

Additive, but the release before does not know that a Batch can hold its Reports back: it
would start every queued step, and pay for it. Before going back to it run
`fdi-agent close-open-steps` (docs/operations/release-checklist.md).

Downgrade drops the Batches. The Processing runs stay, with what they cost. It refuses while
a Batch has unfinished Reports, which the release before would start and pay for.

Revision ID: 0047
Revises: 0046
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "processing_batch",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("app_user.id"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("pause_reason", sa.String(16), nullable=True),
        sa.Column("spending_limit_inr", sa.Numeric(12, 4), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('draft','running','paused','finished')",
                           name="ck_processing_batch_status"),
        sa.CheckConstraint("pause_reason IN ('person','spending_limit')",
                           name="ck_processing_batch_pause_reason"),
        sa.CheckConstraint("(status = 'paused') = (pause_reason IS NOT NULL)",
                           name="ck_processing_batch_paused"),
        sa.CheckConstraint("(status = 'finished') = (finished_at IS NOT NULL)",
                           name="ck_processing_batch_finished"),
        sa.CheckConstraint("spending_limit_inr > 0", name="ck_processing_batch_limit"),
    )
    op.add_column("processing_run", sa.Column(
        "batch_id", sa.String(36),
        sa.ForeignKey("processing_batch.id"), nullable=True))
    op.add_column("processing_run", sa.Column("batch_doc_id", sa.String(36), nullable=True))
    op.create_index("ix_processing_run_batch_id", "processing_run", ["batch_id"])


def downgrade() -> None:
    unfinished = op.get_bind().scalar(sa.text(
        "SELECT count(*) FROM processing_run r JOIN processing_batch b ON b.id = r.batch_id "
        "WHERE r.finished_at IS NULL AND b.status <> 'finished'"))
    if unfinished:
        raise RuntimeError(f"{unfinished} Report(s) of Batches are unfinished. Run "
                           "`fdi-agent close-open-steps` first.")
    op.drop_index("ix_processing_run_batch_id", table_name="processing_run")
    # Not there in a database that was migrated before this revision had it.
    op.execute("ALTER TABLE processing_run DROP COLUMN IF EXISTS batch_doc_id")
    op.drop_column("processing_run", "batch_id")
    op.drop_table("processing_batch")
