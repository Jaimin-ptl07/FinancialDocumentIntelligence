"""Jobs' ORM models: the API job (`api_job`, T5), the transactional outbox
(`outbox_event`, S6, ADR-0010) and the answers kept for requests that are sent again
(`idempotency_key`, #231)."""

from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


class ApiJob(Base):
    """One polled request to an expensive route (T5): `/ask`, an
    Extraction run, a research report or an eval run (and, before #62 retired
    them, a document extraction or a factsheet).

    `params` is the validated request the route accepted; `result` is the
    body the route used to return inline -- JSON, or, for an XBRL factsheet,
    the XML document as a JSON string. Status is its own vocabulary, not
    `StageStatus`: a job SUCCEEDS (the caller's request was answered), a
    stage is DONE (an artifact exists); conflating them would make the jobs
    endpoint say `done` for ping runs and `succeeded` for these."""

    __tablename__ = "api_job"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('ask','extract','factsheet','eval','extraction','research_report',"
            "'llm_eval')",
            name="ck_api_job_kind"
        ),
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed')", name="ck_api_job_status"
        ),
        Index("ix_api_job_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    params: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    result: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # The lease the worker running this job holds (migration 0021): a
    # duplicate or redelivered message claims the job only once its holder's
    # heartbeat has gone stale. See fdi.modules.jobs.leases.
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OutboxEventRow(Base):
    """A broker message owed, written in the transaction that made it owed
    (ADR-0010). The relay publishes it and stamps `published_at`."""

    __tablename__ = "outbox_event"
    __table_args__ = (
        CheckConstraint("topic IN ('agent_run','api_job')", name="ck_outbox_event_topic"),
        Index(
            "ix_outbox_event_unsent", "available_at",
            postgresql_where="published_at IS NULL",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    topic: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class IdempotencyKey(Base):
    """The answer to a request that carried an `Idempotency-Key`, written in the transaction
    that did its work. Without a `status_code` the work is still being done, which only that
    transaction can see. `route` is the name of the endpoint function."""

    __tablename__ = "idempotency_key"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True)
    route: Mapped[str] = mapped_column(String(100), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Not JSONB: it can hold what a person typed, and JSONB rejects \u0000.
    body: Mapped[object | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
