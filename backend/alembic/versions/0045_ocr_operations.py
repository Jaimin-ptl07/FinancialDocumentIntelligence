"""A PDF sent to OCR is recorded before it is sent (ticket #222)

`ocr_operation` -- one PDF sent to Azure for a Report, with the token that collects its
result, so a step that is tried again does not send it again. Deleted with its Report.
`ocr_usage_event.uncertain` -- no result came of it, so Azure may have charged for it or not.
Additive; old Reports have no operation, and their charges are certain.

Revision ID: 0045
Revises: 0044
Create Date: 2027-01-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ocr_operation",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("doc_id", sa.String(36),
                  sa.ForeignKey("document.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stage_run_id", sa.String(36),
                  sa.ForeignKey("stage_run.id", ondelete="CASCADE"), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("token", sa.Text(), nullable=True),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("page_price_inr", sa.Numeric(12, 4), nullable=False),
        sa.Column("azure_model", sa.String(64), nullable=False),
        sa.Column("repeat_allowed", sa.Boolean(), server_default=sa.text("false"),
                  nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.CheckConstraint(
            "state IN ('submitting','accepted','collected','uncertain','expired')",
            name="ck_ocr_operation_state"),
    )
    op.create_index("ix_ocr_operation_doc_id", "ocr_operation", ["doc_id"])
    op.create_index("ix_ocr_operation_stage_run_id", "ocr_operation", ["stage_run_id"])
    op.create_index("uq_ocr_operation_open", "ocr_operation", ["doc_id"], unique=True,
                    postgresql_where=sa.text("state IN ('submitting','accepted')"))
    op.add_column("ocr_usage_event", sa.Column(
        "uncertain", sa.Boolean(), server_default=sa.text("false"), nullable=False))


def downgrade() -> None:
    op.drop_column("ocr_usage_event", "uncertain")
    op.drop_table("ocr_operation")
