"""One append-only record of who did what, when (UX7, #88, ADR-0018)

* `audit_event` -- written in the same transaction as the change it records.
  Subjects are named (`subject_type`, `subject_id`), not foreign keys, so a
  deleted Workspace or Report keeps its history; only `user_id` references
  `app_user` (accounts are deactivated, never deleted).
* Append-only is enforced by a trigger that raises on UPDATE and DELETE (and
  one refusing TRUNCATE). The app connects as the role that owns the tables
  -- compose creates one Postgres user (`POSTGRES_USER`) and there is no
  separate app role -- so REVOKE would be a no-op against the owner; a
  trigger binds the owner too.
* `source_table` / `source_id` -- set only on rows `fdi-audit backfill`
  copies from an older change table; unique, so re-running it is a no-op.
* `app_user.is_admin` -- an admin sees every Invitee's Audit events; everyone
  else sees only their own. Default false; granted by `fdi-admin grant-admin`.

Additive: no existing table loses a column or a row.

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_user", sa.Column(
        "is_admin", sa.Boolean(), server_default=sa.false(), nullable=False))

    op.create_table(
        "audit_event",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True),
                  server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("user_id", sa.String(36),
                  sa.ForeignKey("app_user.id", name="fk_audit_event_user_id"), nullable=True),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("path", sa.String(16), nullable=False),
        sa.Column("subject_type", sa.String(40), nullable=False),
        sa.Column("subject_id", sa.String(64), nullable=False),
        sa.Column("company_id", sa.String(36), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("details", JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("request_id", sa.String(36), nullable=True),
        sa.Column("source_table", sa.String(40), nullable=True),
        sa.Column("source_id", sa.String(64), nullable=True),
        sa.CheckConstraint("actor_kind IN ('user','agent','system')",
                           name="ck_audit_event_actor_kind"),
        sa.CheckConstraint("path IN ('research','extraction','filings','schema')",
                           name="ck_audit_event_path"),
        sa.CheckConstraint("octet_length(details::text) <= 16384",
                           name="ck_audit_event_details_size"),
        sa.UniqueConstraint("source_table", "source_id", name="uq_audit_event_source"),
    )
    op.create_index("ix_audit_event_user_occurred", "audit_event",
                    ["user_id", sa.text("occurred_at DESC")])
    op.create_index("ix_audit_event_company_occurred", "audit_event",
                    ["company_id", "occurred_at"])
    op.create_index("ix_audit_event_path_occurred", "audit_event", ["path", "occurred_at"])
    op.create_index("ix_audit_event_subject", "audit_event", ["subject_type", "subject_id"])
    op.create_index("ix_audit_event_occurred", "audit_event",
                    [sa.text("occurred_at DESC"), sa.text("id DESC")])

    op.execute("""
        CREATE FUNCTION audit_event_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_event is append-only: % refused', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER audit_event_no_update_delete
        BEFORE UPDATE OR DELETE ON audit_event
        FOR EACH ROW EXECUTE FUNCTION audit_event_append_only()
    """)
    op.execute("""
        CREATE TRIGGER audit_event_no_truncate
        BEFORE TRUNCATE ON audit_event
        FOR EACH STATEMENT EXECUTE FUNCTION audit_event_append_only()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_event_no_truncate ON audit_event")
    op.execute("DROP TRIGGER IF EXISTS audit_event_no_update_delete ON audit_event")
    op.execute("DROP FUNCTION IF EXISTS audit_event_append_only()")
    op.drop_index("ix_audit_event_occurred", table_name="audit_event")
    op.drop_index("ix_audit_event_subject", table_name="audit_event")
    op.drop_index("ix_audit_event_path_occurred", table_name="audit_event")
    op.drop_index("ix_audit_event_company_occurred", table_name="audit_event")
    op.drop_index("ix_audit_event_user_occurred", table_name="audit_event")
    op.drop_table("audit_event")
    op.drop_column("app_user", "is_admin")
