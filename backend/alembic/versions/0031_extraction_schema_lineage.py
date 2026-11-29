"""An Extraction schema's lineage: which schema and version it was forked from (UX5, #86)

* `extraction_schema.forked_from_schema_id` -- the schema this one was
  forked (copied) from. ON DELETE SET NULL: no schema is deleted today, but a
  fork must never block or vanish with its source.
* `extraction_schema.forked_from_version` -- the published version of that
  schema the fork started from ("forked from FDI standard v4").

Both NULL for a schema created empty, and for every schema created before
this revision (copies made before it carry no lineage; nothing recorded it).
A change note on publish needs no column: `extraction_schema_version.notes`
already exists (0019). The API now requires one; old versions without a note
stay valid.

Additive: no existing table loses a column or a row.

#85 adds 0030 in parallel. Whichever of the two merges second re-points its
down_revision to the other ("0030" here, or "0031" there).

Revision ID: 0031
Revises: 0029
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "extraction_schema",
        sa.Column(
            "forked_from_schema_id",
            sa.String(36),
            sa.ForeignKey(
                "extraction_schema.id",
                name="fk_extraction_schema_forked_from",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "extraction_schema", sa.Column("forked_from_version", sa.Integer(), nullable=True)
    )
    op.create_index(
        "ix_extraction_schema_forked_from", "extraction_schema", ["forked_from_schema_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_extraction_schema_forked_from", table_name="extraction_schema")
    op.drop_column("extraction_schema", "forked_from_version")
    op.drop_column("extraction_schema", "forked_from_schema_id")
