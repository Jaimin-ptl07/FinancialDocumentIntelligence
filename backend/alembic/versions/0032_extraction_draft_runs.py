"""Draft Extraction runs, and runs filterable by schema (UX6, #87)

* `extraction_run.schema_id` -- the schema a run read with. Backfilled from
  the run's version; a draft run has no version, so the schema has to be
  named on the run itself. Lets `GET /extractions?schema_id=` filter
  without a join, and is indexed with the run's owner and start time.
* `extraction_run.schema_version_id` becomes nullable: a draft run names no
  published version.
* `extraction_run.is_draft` -- the run ran the schema's draft as a dry run.
  Its reads are never authoritative (ADR-0023): no Report view, Financial
  fact or agent tool uses them until a run of a published version adopts
  them.
* `extraction_run.draft_snapshot` -- the draft as it was when the run
  started (Fields with their definition hashes, groups, review threshold,
  revision), so the run stays reproducible after the draft changes.

A CHECK keeps the two kinds apart: a draft run has a snapshot and no
version, a published run a version and no snapshot.

* `value_review.action` may also be `rejected` (the results grid's Reject:
  the value as read is wrong and nothing replaces it).

Additive for existing rows: every run before this revision is a published
run and keeps its version.

Revision ID: 0032
Revises: 0031
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "extraction_run",
        sa.Column(
            "schema_id",
            sa.String(36),
            sa.ForeignKey("extraction_schema.id", name="fk_extraction_run_schema"),
            nullable=True,
        ),
    )
    op.execute(
        "UPDATE extraction_run r SET schema_id = v.schema_id "
        "FROM extraction_schema_version v WHERE v.id = r.schema_version_id"
    )
    op.alter_column("extraction_run", "schema_id", nullable=False)
    op.alter_column("extraction_run", "schema_version_id", nullable=True)
    op.add_column(
        "extraction_run",
        sa.Column("is_draft", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("extraction_run", sa.Column("draft_snapshot", JSONB(), nullable=True))
    op.create_check_constraint(
        "ck_extraction_run_definition",
        "extraction_run",
        "(is_draft AND schema_version_id IS NULL AND draft_snapshot IS NOT NULL)"
        " OR (NOT is_draft AND schema_version_id IS NOT NULL AND draft_snapshot IS NULL)",
    )
    op.create_index(
        "ix_extraction_run_user_schema", "extraction_run", ["user_id", "schema_id", "created_at"]
    )
    op.drop_constraint("ck_value_review_action", "value_review", type_="check")
    op.create_check_constraint(
        "ck_value_review_action", "value_review",
        "action IN ('accepted','corrected','rejected')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM value_review WHERE action = 'rejected'")
    op.drop_constraint("ck_value_review_action", "value_review", type_="check")
    op.create_check_constraint(
        "ck_value_review_action", "value_review", "action IN ('accepted','corrected')"
    )
    # Draft runs cannot be represented without these columns: drop them (and
    # what hangs off them) before restoring NOT NULL on the version.
    op.execute("DELETE FROM extraction_run WHERE is_draft")
    op.drop_index("ix_extraction_run_user_schema", table_name="extraction_run")
    op.drop_constraint("ck_extraction_run_definition", "extraction_run", type_="check")
    op.drop_column("extraction_run", "draft_snapshot")
    op.drop_column("extraction_run", "is_draft")
    op.alter_column("extraction_run", "schema_version_id", nullable=False)
    op.drop_column("extraction_run", "schema_id")
