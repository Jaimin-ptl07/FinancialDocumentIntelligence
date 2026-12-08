"""Where an Observation's unit was read (#68)

A note table with no unit line of its own now inherits the unit its note
declared under its heading, or the notes' general declaration ("All amounts
in ₹ crore, unless otherwise stated") -- see `fdi.shared.reporting_unit`.
`financial_observation.unit_source` records where each unit came from, so an
inherited unit can always be told apart from a printed one:

* `table` -- printed at the table (its caption or unit line);
* `line_kind` -- per-share rupees, a count or a ratio, from the line's kind;
* `note_heading` -- inherited from the note's own declaration;
* `notes_declaration` -- inherited from the notes' general declaration;
* `` -- unknown, or projected before this column existed.

The projection is rebuildable (ADR-0006): `fdi-facts backfill` re-projects
every Report, because the projection version is part of its key.

Additive: no existing table loses a column or a row.

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "financial_observation",
        sa.Column("unit_source", sa.String(24), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("financial_observation", "unit_source")
