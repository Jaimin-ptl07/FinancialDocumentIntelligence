"""A Company's sector (UX2, #83)

* `company.sector` -- free text an Invitee enters when creating or editing a
  Company ("Oil & gas", "Banking"). Nullable: Companies created by the issuer
  stage from a CIN have none until an Invitee sets one. Shown and sorted on
  the Companies list; never used to identify a Company (the CIN does that,
  ADR-0003).

Additive: no existing table loses a column or a row.

#84 owns 0028. If #84 merges first, this revision's down_revision becomes
"0028" at merge.

Revision ID: 0029
Revises: 0027
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("company", sa.Column("sector", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("company", "sector")
