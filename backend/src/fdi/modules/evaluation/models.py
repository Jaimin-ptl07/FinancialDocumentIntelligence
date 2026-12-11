"""evaluation's ORM rows: an eval run of a candidate over a dataset version
(`eval_run`) and its per-case scores (`eval_case_result`). Timestamps are
server-side."""

from datetime import datetime

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


class EvalRun(Base):
    __tablename__ = "eval_run"
    __table_args__ = (
        Index("ix_eval_run_dataset_metric", "dataset_name", "metric_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    candidate_name: Mapped[str] = mapped_column(String(128), nullable=False)
    candidate_version: Mapped[int] = mapped_column(nullable=False)
    dataset_name: Mapped[str] = mapped_column(String(128), nullable=False)
    dataset_version: Mapped[int] = mapped_column(nullable=False)
    metric_name: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate: Mapped[float] = mapped_column(Float(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EvalCaseResult(Base):
    __tablename__ = "eval_case_result"
    # Named as migration 0004 created it (not `index=True`'s default name).
    __table_args__ = (Index("ix_eval_case_result_run", "eval_run_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    eval_run_id: Mapped[str] = mapped_column(ForeignKey("eval_run.id"), nullable=False)
    case_id: Mapped[str] = mapped_column(String(128), nullable=False)
    score: Mapped[float] = mapped_column(Float(), nullable=False)
