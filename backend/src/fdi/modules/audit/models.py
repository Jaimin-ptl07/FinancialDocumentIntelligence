"""Audit's ORM model: the append-only Audit event row (UX7, #88, ADR-0018)."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


class AuditEventRow(Base):
    """One append-only record of who did what, when -- written in the same
    transaction as the change it records (`repositories.events.record_audit`).
    A trigger refuses UPDATE and DELETE (migration 0027).

    Subjects are named, not referenced: a deleted Workspace or Report keeps
    its history, so only `user_id` is a foreign key. `source_table` /
    `source_id` are set only on rows the backfill copied from an older
    change table, and make re-running it a no-op."""

    __tablename__ = "audit_event"
    __table_args__ = (
        CheckConstraint("actor_kind IN ('user','agent','system')",
                        name="ck_audit_event_actor_kind"),
        CheckConstraint("path IN ('research','extraction','filings','schema','registry')",
                        name="ck_audit_event_path"),
        CheckConstraint("octet_length(details::text) <= 16384",
                        name="ck_audit_event_details_size"),
        UniqueConstraint("source_table", "source_id", name="uq_audit_event_source"),
        Index("ix_audit_event_user_occurred", "user_id", sql_text("occurred_at DESC")),
        Index("ix_audit_event_company_occurred", "company_id", "occurred_at"),
        Index("ix_audit_event_path_occurred", "path", "occurred_at"),
        Index("ix_audit_event_subject", "subject_type", "subject_id"),
        Index("ix_audit_event_occurred", sql_text("occurred_at DESC"), sql_text("id DESC")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # clock_timestamp(), not now(): two events in one transaction keep their order.
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )
    user_id: Mapped[str | None] = mapped_column(ForeignKey("app_user.id"), nullable=True)
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    path: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(40), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False)
    company_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    request_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_table: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
