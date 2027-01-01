"""Documents' ORM models: the Report (`document`), the requests to process it
(`processing_run`), those an admin groups (`processing_batch`), and the attempts at each
step (`stage_run`), with the stage lifecycle states. Timestamps are server-side: the
DB clock is the single source of truth, and this keeps wall-clock out of
artifact bodies (Global Constraint 6)."""

import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


class StageStatus(enum.StrEnum):
    """Stage lifecycle states.

    `StrEnum`, not `(str, enum.Enum)` -- ruff UP042 rejects the latter, and it is
    right to. Both give `StageStatus.QUEUED == "queued"`, but on 3.11+ a
    str-mixin enum's `__format__` returns the *repr-ish* name: measured here on
    3.13.7, `f"{StageStatus.QUEUED}"` -> 'StageStatus.QUEUED', and so does
    `str()` and `%s`. Equality, `in`, and `"".join()` all still yield 'queued',
    so the mistake survives every obvious smoke test and surfaces only where a
    status reaches a log line or an f-string'd query -- the two places we would
    read it to debug something else. StrEnum renders 'queued' on every path.
    """

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Document(Base):
    __tablename__ = "document"
    __table_args__ = (
        UniqueConstraint("checksum", name="uq_document_checksum"),
        CheckConstraint(
            "link_status IN ('linked','awaiting_confirmation','unidentified')",
            name="ck_document_link_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    byte_size: Mapped[int | None] = mapped_column(nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    doc_key: Mapped[str | None] = mapped_column(String(256), nullable=True)
    version: Mapped[int | None] = mapped_column(nullable=True)
    # The Company this Report is filed under (ADR-0003); None until the
    # issuer stage + company registry have identified it.
    company_id: Mapped[str | None] = mapped_column(
        ForeignKey("company.id"), nullable=True, index=True
    )
    # Report metadata (S2.2, migration 0015), written by the company registry
    # from the issuer artifact. Statement bases are NOT here: they are read
    # from the basis segmentation ("bases present").
    fiscal_year: Mapped[str | None] = mapped_column(String(16), nullable=True)
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    report_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    link_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    link_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # None while `fiscal_year` is the issuer stage's reading;
    # "confirmed_by_invitee" once an Invitee corrected it (S2.3, migration
    # 0018) -- re-resolving the Report then leaves it alone.
    fiscal_year_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ProcessingBatch(Base):
    """Reports an admin has processed together (E2 spec §4.1). Its runs refer to it, also
    after their Reports are deleted: what it has spent and how many came out how is computed
    from them."""

    __tablename__ = "processing_batch"
    __table_args__ = (
        CheckConstraint("status IN ('draft','running','paused','finished')",
                        name="ck_processing_batch_status"),
        CheckConstraint("pause_reason IN ('person','spending_limit')",
                        name="ck_processing_batch_pause_reason"),
        CheckConstraint("(status = 'paused') = (pause_reason IS NOT NULL)",
                        name="ck_processing_batch_paused"),
        CheckConstraint("(status = 'finished') = (finished_at IS NOT NULL)",
                        name="ck_processing_batch_finished"),
        CheckConstraint("spending_limit_inr > 0", name="ck_processing_batch_limit"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    owner_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="draft", server_default="draft", nullable=False)
    pause_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    spending_limit_inr: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When it last began to run, or a person's pause ended at its spending limit: its steps
    # were held back until then, and did not wait for anything else.
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProcessingRun(Base):
    """One request to process a Report (E2 spec §4.1), open until `finished_at`.

    It outlives its Report: erasing one clears `doc_id` and keeps the file name
    and the cost, so money already spent stays recorded."""

    __tablename__ = "processing_run"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('complete','with_gaps','stopped','cancelled')",
            name="ck_processing_run_outcome",
        ),
        CheckConstraint(
            "(finished_at IS NULL) = (outcome IS NULL)", name="ck_processing_run_finished"
        ),
        Index("uq_processing_run_open", "doc_id", unique=True,
              postgresql_where=text("finished_at IS NULL")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str | None] = mapped_column(
        ForeignKey("document.id", ondelete="SET NULL"), index=True, nullable=True
    )
    filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    # None when no Invitee asked: a command, or the system itself.
    requested_by: Mapped[str | None] = mapped_column(ForeignKey("app_user.id"), nullable=True)
    from_stage: Mapped[str] = mapped_column(String(64), nullable=False)
    # The steps it covers, widened when a request joins it while it is open.
    plan: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    # Asked for by name but not queued yet, because a step before them is pending.
    # Any left when the run closes could not run: an input could not be made.
    requested_steps: Mapped[list[str]] = mapped_column(
        JSON, default=list, server_default="[]", nullable=False
    )
    retry_of: Mapped[str | None] = mapped_column(ForeignKey("processing_run.id"), nullable=True)
    # None: an everyday request.
    batch_id: Mapped[str | None] = mapped_column(
        ForeignKey("processing_batch.id"), index=True, nullable=True)
    # The Report, also once it is deleted: it may have several runs in its Batch, and counts
    # there as one.
    batch_doc_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # What is missing, by step name.
    gaps: Mapped[dict[str, object] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    cost_inr: Mapped[Decimal] = mapped_column(
        Numeric(12, 4), default=Decimal(0), server_default="0", nullable=False
    )


class StageRun(Base):
    """One attempt at one step. A `queued` row is owed work: it is what a worker
    claims. Rows from before Processing runs have no `processing_run_id`."""

    __tablename__ = "stage_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','done','failed')", name="ck_stage_run_status"
        ),
        Index("uq_stage_run_open", "doc_id", "stage_name", unique=True,
              postgresql_where=text(
                  "status IN ('queued','running') AND processing_run_id IS NOT NULL")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(ForeignKey("document.id"), index=True, nullable=False)
    stage_name: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    # Both None until a worker claims the row: only then are they known.
    stage_version: Mapped[int | None] = mapped_column(nullable=True)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    output_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    artifact_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    processing_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("processing_run.id"), index=True, nullable=True
    )
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    # Not to be started before this time (a retry waits here, not in a worker).
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When the step was first due, if it could not be started then (`available_at` moves
    # each time), or if an outage ended the attempt before it, which does not count.
    owed_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When it read its inputs. None on old rows, which began when created.
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Of a step that is done: what its result is missing. Of one that failed for want of a
    # stored result: which (`services/retries.py`). Of an `ocr` that waits for its Batch's
    # spending limit: what it needs (`NEEDS_INR`).
    gaps: Mapped[dict[str, object] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Asked for again while it was running: owed once more after this attempt.
    rerun_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )

    @property
    def failure(self) -> str | None:
        """`error`, unless the step only waits to be sent again: then it says why, and
        nothing has failed."""
        return None if self.status == StageStatus.QUEUED else self.error


class PaidAnswer(Base):
    """What a model answered to one request of a step (E2 spec §6.1). `request_hash` covers
    all that the answer depends on, so another prompt or model is another request."""

    __tablename__ = "paid_answer"
    __table_args__ = (
        UniqueConstraint("doc_id", "stage_name", "request_hash", name="uq_paid_answer_request"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), nullable=False)
    stage_name: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    answer: Mapped[object] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OcrOperation(Base):
    """One PDF sent to Azure OCR, recorded before it is sent (E2 spec §6.2), so that a
    worker that is lost leaves a trace of what may have been charged.

    `submitting` and `accepted` are open, and a Report has at most one such row. It ends
    `collected`, `uncertain` (no reply came) or `expired` (accepted, but its result will
    never come). A submission that Azure refused, or that never left, has no row."""

    __tablename__ = "ocr_operation"
    __table_args__ = (
        CheckConstraint(
            "state IN ('submitting','accepted','collected','uncertain','expired')",
            name="ck_ocr_operation_state",
        ),
        Index("uq_ocr_operation_open", "doc_id", unique=True,
              postgresql_where=text("state IN ('submitting','accepted')")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), index=True, nullable=False)
    # The attempt that sent it. A later one may collect the result.
    stage_run_id: Mapped[str] = mapped_column(
        ForeignKey("stage_run.id", ondelete="CASCADE"), index=True, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    # With the key of FDI it gives access to the result: kept only while `accepted`.
    token: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Counted in the file, or by Azure once the result is there. None: it could not be.
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # What a charge is made up of, as it was when the PDF was sent.
    page_price_inr: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    azure_model: Mapped[str] = mapped_column(String(64), nullable=False)
    # A person has asked for `ocr` again since. If this one is lost, that no longer keeps
    # the PDF from being sent.
    repeat_allowed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)


class ServiceHealth(Base):
    """The circuit breaker of one outside service, shared by every worker (E2 spec §5.3).
    There is no row until the service fails for the first time.

    `open`: it is away, and the steps that need it wait. `testing`: one of them,
    `test_step_id`, was let through to try it."""

    __tablename__ = "service_health"
    __table_args__ = (
        CheckConstraint("state IN ('closed','open','testing')", name="ck_service_health_state"),
    )

    service: Mapped[str] = mapped_column(String(32), primary_key=True)
    state: Mapped[str] = mapped_column(
        String(16), default="closed", server_default="closed", nullable=False)
    # In a row, while it is closed.
    failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    # While it is open: when the next step may try it.
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cooldown_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    unavailable_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    # No foreign key: the step may be deleted with its Report, which ends the test.
    test_step_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # The technical text, for admins only. It stays after the service is back.
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
