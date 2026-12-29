"""Extraction's ORM models (S3, ADR-0004, migration 0019): schemas, their
published versions and Fields, the draft, runs, Field reads and their reviews,
plus `authoritative_read`, the predicate every reader of reviewed values filters
on. Timestamps are server-side."""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ColumnElement,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, aliased, mapped_column

from fdi.infrastructure.db.base import Base

# --- Extraction schemas, reads and runs (S3, ADR-0004, migration 0019) -------


class ExtractionSchema(Base):
    """A named list of Fields. `owner_user_id` NULL means FDI owns it (the
    standard schema, identified by `standard_key`); only the owner edits,
    every Invitee reads, copies and runs (#16)."""

    __tablename__ = "extraction_schema"
    __table_args__ = (
        Index("ix_extraction_schema_forked_from", "forked_from_schema_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("app_user.id"), index=True, nullable=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    standard_key: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    # Lineage (#86, migration 0031): the schema and published version this
    # one was forked from. NULL for a schema created empty.
    forked_from_schema_id: Mapped[str | None] = mapped_column(
        ForeignKey("extraction_schema.id", name="fk_extraction_schema_forked_from",
                   ondelete="SET NULL"),
        nullable=True,
    )
    forked_from_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ExtractionSchemaVersion(Base):
    """A published, immutable version. Its Fields are `ExtractionField` rows."""

    __tablename__ = "extraction_schema_version"
    __table_args__ = (
        UniqueConstraint("schema_id", "version", name="uq_extraction_schema_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    schema_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_schema.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    review_threshold: Mapped[float] = mapped_column(Float, nullable=False)
    groups: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    field_count: Mapped[int] = mapped_column(Integer, nullable=False)
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    source_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_by: Mapped[str | None] = mapped_column(ForeignKey("app_user.id"), nullable=True)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ExtractionField(Base):
    """One Field of one published version. `field_id` is the identity the
    Field keeps across versions; `definition` is
    `fdi.modules.extraction.domain.schema.field_to_mapping`."""

    __tablename__ = "extraction_field"
    __table_args__ = (
        UniqueConstraint("version_id", "field_id", name="uq_extraction_field_identity"),
        UniqueConstraint("version_id", "position", name="uq_extraction_field_position"),
        Index(
            "uq_extraction_field_tag", "version_id", "tag",
            unique=True, postgresql_where=text("tag IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_schema_version.id", ondelete="CASCADE"), nullable=False
    )
    field_id: Mapped[str] = mapped_column(String(36), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    definition: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class ExtractionSchemaDraft(Base):
    """A schema's one mutable draft. `revision` increments on every write; a
    write naming a stale revision is refused, so two tabs never clobber."""

    __tablename__ = "extraction_schema_draft"

    schema_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_schema.id", ondelete="CASCADE"), primary_key=True
    )
    base_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    fields: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    groups: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    review_threshold: Mapped[float] = mapped_column(Float, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(ForeignKey("app_user.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ExtractionRun(Base):
    """One Extraction run. A run of a published version names it
    (`schema_version_id`); a **draft run** (#87, migration 0032) runs the
    schema's draft as a dry run and carries a frozen copy of the draft it
    ran (`draft_snapshot`), so it stays reproducible after the draft moves
    on. Draft runs' reads are never authoritative (ADR-0023)."""

    __tablename__ = "extraction_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','succeeded','partial','failed')",
            name="ck_extraction_run_status",
        ),
        CheckConstraint(
            "(is_draft AND schema_version_id IS NULL AND draft_snapshot IS NOT NULL)"
            " OR (NOT is_draft AND schema_version_id IS NOT NULL AND draft_snapshot IS NULL)",
            name="ck_extraction_run_definition",
        ),
        Index("ix_extraction_run_user_created", "user_id", "created_at"),
        Index("ix_extraction_run_user_schema", "user_id", "schema_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    schema_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_schema.id", name="fk_extraction_run_schema"), nullable=False
    )
    schema_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("extraction_schema_version.id"), nullable=True
    )
    is_draft: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    draft_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    api_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("api_job.id", ondelete="SET NULL"), nullable=True
    )
    retry_of: Mapped[str | None] = mapped_column(ForeignKey("extraction_run.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    field_ids: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    forced_field_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    counts: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ExtractionRunReport(Base):
    __tablename__ = "extraction_run_report"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_run.id", ondelete="CASCADE"), primary_key=True
    )
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    counts: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class FieldRead(Base):
    """One immutable read of one Field from one Report version (ADR-0004).
    Never updated, except to be marked superseded by a forced re-read."""

    __tablename__ = "field_read"
    __table_args__ = (
        # The live cache: at most one un-superseded read per key (migration 0019).
        Index(
            "uq_field_read_live_key", "doc_id", "field_id", "cache_key",
            unique=True, postgresql_where=text("superseded_at IS NULL"),
        ),
        Index("ix_field_read_doc_field_created", "doc_id", "field_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), nullable=False
    )
    field_id: Mapped[str] = mapped_column(String(36), nullable=False)
    cache_key: Mapped[str] = mapped_column(String(64), nullable=False)
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    retrieval_version: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    basis: Mapped[str | None] = mapped_column(String(16), nullable=True)
    provenance: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    answered: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("extraction_run.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    superseded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ValueReview(Base):
    """An Invitee's accept or correct of one read: beside it, never over it."""

    __tablename__ = "value_review"
    __table_args__ = (Index("ix_value_review_read_created", "read_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    read_id: Mapped[str] = mapped_column(
        ForeignKey("field_read.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ValueCorrection(Base):
    """An Invitee's request to correct one read, until Atlas allows or refuses
    it (ADR-0029). `review_id` is set in the transaction that adds the review,
    so it proves whether the correction happened."""

    __tablename__ = "value_correction"
    __table_args__ = (
        CheckConstraint("status IN ('waiting','applied','refused')",
                        name="ck_value_correction_status"),
        CheckConstraint("(status = 'applied') = (review_id IS NOT NULL)",
                        name="ck_value_correction_applied"),
        Index("ix_value_correction_read_created", "read_id", "created_at"),
        # At most one correction of a read waits at a time.
        Index("uq_value_correction_waiting", "read_id", unique=True,
              postgresql_where=text("status = 'waiting'")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    read_id: Mapped[str] = mapped_column(
        ForeignKey("field_read.id", ondelete="CASCADE"), nullable=False
    )
    # The review the Invitee saw; another one since makes this request stale.
    base_review_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    value: Mapped[object] = mapped_column(JSONB, nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    # What the approver sees. Stored, because Atlas refuses a changed request.
    request: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="waiting")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Raised when a lookup finds nothing: whoever started before may not apply it.
    epoch: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    action_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    review_id: Mapped[str | None] = mapped_column(
        ForeignKey("value_review.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ExtractionRunItem(Base):
    """What one run did for one Field x Report, and why (the plan's reason)."""

    __tablename__ = "extraction_run_item"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("extraction_run.id", ondelete="CASCADE"), primary_key=True
    )
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), primary_key=True
    )
    field_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    read_id: Mapped[str | None] = mapped_column(
        ForeignKey("field_read.id", ondelete="SET NULL"), nullable=True
    )


def authoritative_read() -> ColumnElement[bool]:
    """A `field_read` FDI may stand behind (ADR-0023): one not made by a
    draft run (a published run's, the retired `POST /extract/document`'s,
    or a run's since gone), or one a run of a PUBLISHED version has used since. A
    draft run's read becomes authoritative only when a published run adopts
    it (reuses it for free), never by being read. Every place a read feeds
    a Report view, a Financial fact or an agent tool filters on this.

    A predicate over extraction's own tables, kept beside them (R3.5) so a
    module's repository that reads reviewed values (facts') joins on
    extraction's models alone (Option 1)."""
    draft_run = aliased(ExtractionRun)
    adopting = aliased(ExtractionRun)
    made_by_draft = (
        select(draft_run.id)
        .where(draft_run.id == FieldRead.run_id, draft_run.is_draft.is_(True))
        .exists()
    )
    adopted = (
        select(ExtractionRunItem.run_id)
        .join(adopting, adopting.id == ExtractionRunItem.run_id)
        .where(ExtractionRunItem.read_id == FieldRead.id, adopting.is_draft.is_(False))
        .exists()
    )
    return or_(~made_by_draft, adopted)
