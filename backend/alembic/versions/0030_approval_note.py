"""An Approval decision's note (UX4, #85)

* `agent_approval.note` -- the optional note an Invitee writes when they
  approve or reject an agent's request inline in the Research chat. Bounded
  to 1,000 characters (the API refuses longer; the CHECK is the backstop).
  Nullable: every decision made before this revision, and every decision
  made without a note, has none.

The note also travels in the `approval.decided` Run event and in the
`approval.decided` Audit event's details (ADR-0018), so the chat and the
Audit log show it without reading this table.

Additive: no existing table loses a column or a row.

Revision ID: 0030
Revises: 0029
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_approval", sa.Column("note", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_agent_approval_note_len", "agent_approval",
        "note IS NULL OR char_length(note) <= 1000")


def downgrade() -> None:
    op.drop_constraint("ck_agent_approval_note_len", "agent_approval", type_="check")
    op.drop_column("agent_approval", "note")
