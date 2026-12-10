from datetime import datetime

from pydantic import BaseModel, Field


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


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4_000)
    # Model steps before a best-effort answer (default 5). Bounded: it is
    # the run's step budget, and configuration's cap still applies.
    max_rounds: int | None = Field(default=None, ge=1, le=50)


class AskCitationView(BaseModel):
    doc_id: str | None = None
    doc_key: str | None = None
    version: int | None = None
    heading: str | None = None
    page: int | None = None
    chunk_id: str | None = None
    table_index: int | None = None
    row_label: str | None = None
    column_header: str | None = None
    node_id: str | None = None


class AskToolTraceEntryView(BaseModel):
    round: int
    tool: str
    arguments: dict[str, object]
    result: object
    error: str | None


class AskResponse(BaseModel):
    answer: str
    citations: list[AskCitationView]
    tool_trace: list[AskToolTraceEntryView]
    # S7, additive: what the answer is (an answer, a clarifying question, a
    # refusal), the scope it used, every Claim with its verification, and the
    # Claims FDI could not verify -- listed apart from the answer text.
    kind: str = "answer"
    scope: dict[str, object] = Field(default_factory=dict)
    claims: list[dict[str, object]] = Field(default_factory=list)
    not_verified: list[dict[str, object]] = Field(default_factory=list)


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
