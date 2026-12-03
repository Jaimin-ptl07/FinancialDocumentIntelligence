"""The Audit log's `registry` path (LLMOps Phase 2 R5, #121; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.5)

The prompt and model registry's Audit events (drafts, evals, approvals,
rollbacks, discards, code drafts) get a path of their own instead of
`research`: `ck_audit_event_path` gains `registry`, and the registry events
already written (`llm_registry.*`) are re-labelled to it.

`audit_event` is append-only (a trigger refuses UPDATE, migration 0027). The
re-label is the one rewrite: it moves only the `path` of `llm_registry.*`
rows, and only here, with the row trigger disabled for that statement inside
this migration's transaction and re-enabled before it commits. Downgrade
re-labels them back to `research` the same way, before the narrower check
returns.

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


def _relabel(old: str, new: str) -> None:
    op.execute(f"ALTER TABLE audit_event DISABLE TRIGGER {_ROW_TRIGGER}")
    op.execute(f"UPDATE audit_event SET path = '{new}' "
               f"WHERE path = '{old}' AND action LIKE 'llm\\_registry.%'")
    op.execute(f"ALTER TABLE audit_event ENABLE TRIGGER {_ROW_TRIGGER}")


def upgrade() -> None:
    op.drop_constraint("ck_audit_event_path", "audit_event", type_="check")
    op.create_check_constraint("ck_audit_event_path", "audit_event", _NEW_PATHS)
    _relabel("research", "registry")


def downgrade() -> None:
    _relabel("registry", "research")
    op.drop_constraint("ck_audit_event_path", "audit_event", type_="check")
    op.create_check_constraint("ck_audit_event_path", "audit_event", _OLD_PATHS)
