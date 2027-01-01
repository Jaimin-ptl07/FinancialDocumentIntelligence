"""What was spent on a Report outlives it (ticket #223)

`ocr_usage_event.doc_id` and `.stage_run_id` may be empty, as they may in
`llm_usage_event`: a Report is deleted and the record of its charges stays, without it.
No row changes.

Going back deletes the OCR charges of deleted Reports, which the older schema cannot hold.

Revision ID: 0046
Revises: 0045
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None

_COLUMNS = ("doc_id", "stage_run_id")


def upgrade() -> None:
    for column in _COLUMNS:
        op.alter_column("ocr_usage_event", column, existing_type=sa.String(36), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM ocr_usage_event WHERE doc_id IS NULL OR stage_run_id IS NULL")
    for column in _COLUMNS:
        op.alter_column("ocr_usage_event", column, existing_type=sa.String(36), nullable=False)
