"""Research chat: multi-Company Conversations and auto-titles (UX3, #84, ADR-0019)

* `conversation.company_ids` -- the Companies a Conversation is about, in
  the order the Invitee chose them (empty: every Report FDI holds). A text
  array with a GIN index, so a Company's Research tab lists its
  Conversations with `company_ids @> ARRAY[id]`. Backfilled from
  `company_id`, which stays as the scope's first Company for every reader
  that knows only one (audit events, Research sessions, `/ask`).
  Elements are not foreign keys (Postgres has none for arrays): a Company
  that disappears drops out of the scope when the supervisor resolves it.
* `conversation.title_source` -- `default` (still "New conversation"),
  `auto` (taken from the first question) or `user` (named or renamed by the
  Invitee). Only a `default` title is replaced automatically. Backfilled:
  rows still titled "New conversation" are `default`, every other `user`.

Additive: no existing table loses a column or a row.

Revision ID: 0028
Revises: 0027
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversation", sa.Column(
        "company_ids", ARRAY(sa.String(36)), server_default=sa.text("'{}'::varchar[]"),
        nullable=False))
    op.add_column("conversation", sa.Column(
        "title_source", sa.String(8), server_default="user", nullable=False))
    op.execute("UPDATE conversation SET company_ids = ARRAY[company_id]::varchar[] "
               "WHERE company_id IS NOT NULL")
    op.execute("UPDATE conversation SET title_source = 'default' "
               "WHERE title = 'New conversation'")
    op.create_check_constraint(
        "ck_conversation_title_source", "conversation",
        "title_source IN ('default','auto','user')")
    op.create_check_constraint(
        "ck_conversation_company_ids", "conversation",
        "cardinality(company_ids) <= 10")
    op.create_index("ix_conversation_company_ids", "conversation", ["company_ids"],
                    postgresql_using="gin")


def downgrade() -> None:
    op.drop_index("ix_conversation_company_ids", table_name="conversation")
    op.drop_constraint("ck_conversation_company_ids", "conversation", type_="check")
    op.drop_constraint("ck_conversation_title_source", "conversation", type_="check")
    op.drop_column("conversation", "title_source")
    op.drop_column("conversation", "company_ids")
