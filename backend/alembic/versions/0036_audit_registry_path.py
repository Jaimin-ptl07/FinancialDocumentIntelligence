"""The Audit log's `registry` path (LLMOps Phase 2 R5, #121; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.5)

The prompt and model registry's Audit events (drafts, evals, approvals,
rollbacks, discards, code drafts) get a path of their own instead of
`research`: `ck_audit_event_path` gains `registry`. Upgrade only widens the
check. `audit_event` is append-only (a trigger refuses UPDATE, migration
0027), so the `llm_registry.*` events written before this migration stay on
`research` as they were recorded; only new events are written on `registry`.

Downgrade must narrow the check again, which no `registry` row would pass:
it re-labels every `registry` row to `research` first, with the row trigger
disabled for that one statement inside the migration's transaction and
re-enabled before it commits.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-03
"""

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None

_OLD_PATHS = "path IN ('research','extraction','filings','schema')"
_NEW_PATHS = "path IN ('research','extraction','filings','schema','registry')"
_ROW_TRIGGER = "audit_event_no_update_delete"


def upgrade() -> None:
    op.drop_constraint("ck_audit_event_path", "audit_event", type_="check")
    op.create_check_constraint("ck_audit_event_path", "audit_event", _NEW_PATHS)


def downgrade() -> None:
    op.execute(f"ALTER TABLE audit_event DISABLE TRIGGER {_ROW_TRIGGER}")
    op.execute("UPDATE audit_event SET path = 'research' WHERE path = 'registry'")
    op.execute(f"ALTER TABLE audit_event ENABLE TRIGGER {_ROW_TRIGGER}")
    op.drop_constraint("ck_audit_event_path", "audit_event", type_="check")
    op.create_check_constraint("ck_audit_event_path", "audit_event", _OLD_PATHS)
