from datetime import datetime

from pydantic import BaseModel


class ReadyView(BaseModel):
    postgres: bool
    s3: bool
    broker: bool


class EvalRequest(BaseModel):
    candidate: str
    dataset: str
    dataset_version: int
    metric: str | None = None


class EvalResultView(BaseModel):
    """The body of a succeeded eval job (formerly /eval's inline response)."""

    run_id: str
    aggregate: float


class LeaderboardEntry(BaseModel):
    candidate: str
    version: int
    aggregate: float


class LeaderboardView(BaseModel):
    leaderboard: list[LeaderboardEntry]


class CorpusTotalsView(BaseModel):
    """Whole-corpus intake figures. `document_count` counts rows,
    `doc_key_count` counts filings (rows grouped on `coalesce(doc_key, id)`),
    so the two differ by exactly the number of re-uploaded versions."""

    document_count: int
    doc_key_count: int
    total_bytes: int
    latest_ingested_at: datetime | None


class StageThroughputView(BaseModel):
    """One pipeline stage, counted over the LATEST run per (document, stage).
    `median_seconds` covers the `done` runs only, and is null when there are
    none -- a stage that has never succeeded has no throughput, which is not
    the same as a throughput of zero. `cost_inr` (costing feature) is the
    corpus-wide total for this stage's billable calls, priced at read time --
    0.0 for every stage except "ocr" and "semantic", the only two that ever
    make a real Azure call."""

    name: str
    done: int
    running: int
    queued: int
    failed: int
    median_seconds: float | None
    cost_inr: float


class AnalyticsView(BaseModel):
    """`GET /analytics`. Corpus-wide and never paginated: the screen that
    reads it shows totals, and a page of totals is not a total."""

    corpus: CorpusTotalsView
    stages: list[StageThroughputView]
    documents_complete: int
    documents_failed: int
    chunk_count: int
    total_cost_inr: float
