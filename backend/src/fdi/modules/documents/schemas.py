"""Documents' HTTP bodies: Report views, stage status and triggers, staleness,
and the costing views (per document, per API job, corpus-wide)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class StaleView(BaseModel):
    stale: list[str]


class ReprocessView(BaseModel):
    dispatched: list[str]


class OcrTriggerView(BaseModel):
    doc_id: str
    stage: str


class SemanticTriggerView(BaseModel):
    doc_id: str
    stage: str


class EmbeddingTriggerView(BaseModel):
    doc_id: str
    stage: str


class GraphLoadTriggerView(BaseModel):
    doc_id: str
    stage: str


class DocumentView(BaseModel):
    id: str
    checksum: str | None
    filename: str | None
    byte_size: int | None
    doc_key: str | None
    version: int | None
    content_type: str | None


class DocumentVersionsView(BaseModel):
    versions: list[DocumentView]


class DocumentSummaryView(BaseModel):
    """One corpus-list row: the latest version of a doc_key, plus a
    {status: count} summary over the latest run per stage name."""

    id: str
    checksum: str | None
    filename: str | None
    byte_size: int | None
    doc_key: str | None
    version: int | None
    content_type: str | None
    stage_counts: dict[str, int]


class DocumentListView(BaseModel):
    documents: list[DocumentSummaryView]
    total: int
    limit: int
    offset: int


class StageStatusView(BaseModel):
    name: str
    status: str
    error: str | None = None


class StagesView(BaseModel):
    stages: list[StageStatusView]


class ProgressOut(BaseModel):
    """How far the current model step has got, in calls."""

    done: int
    total: int


class StepOut(BaseModel):
    """One processing step of a Report. `problem`: why it stopped, in plain words."""

    name: str
    title: str
    status: Literal["done", "running", "queued", "failed", "not_done"]
    problem: str | None = None


class RetryIn(BaseModel):
    """What the person agreed to pay, as it was shown. Without it, only what is free.
    `accept_unknown_cost` is for a `retry_cost_inr` of null, and for nothing else."""

    accepted_cost_inr: float = Field(default=0.0, ge=0)
    accept_unknown_cost: bool = False


class ProcessingOut(BaseModel):
    """What happened to a Report, in plain words (E2 spec §9). `search` and `figures` say
    what can be used now, also while an update is under way (`updating`) or after one that
    failed. No text in it is technical: nothing here is for admins only."""

    state: Literal["waiting", "processing", "retrying", "waiting_for_service", "finished",
                   "with_gaps", "stopped"]
    message: str
    search: Literal["ready", "not_ready"]
    figures: Literal["ready", "incomplete", "needs_confirmation", "not_ready"]
    updating: bool
    steps_done: int
    steps_total: int
    # Reports asked for earlier that are not finished; None unless this one waits to start.
    ahead: int | None
    # The step at work, or the one that is waited for or stopped.
    step: str | None
    progress: ProgressOut | None
    attempt: int | None
    max_attempts: int | None
    next_attempt_at: datetime | None
    gaps: list[str]
    can_retry: bool
    # What a Retry is expected to cost now, and how that was estimated. 0: nothing. None
    # with a basis: it costs something that cannot be estimated. None without one: there is
    # nothing to retry.
    retry_cost_inr: float | None
    retry_cost_basis: str | None
    # What processing the Report has cost so far.
    cost_inr: float
    steps: list[StepOut]


class CostBySourceView(BaseModel):
    """One usage source's totals for a document, priced into INR at read
    time (costing feature, docs/superpowers/specs/2026-07-28-costing-
    feature-design.md). `page_count` is 0 for every LLM source;
    `input_tokens`/`output_tokens` are 0 for "ocr"."""

    source: str
    call_count: int
    page_count: int
    input_tokens: int
    output_tokens: int
    duration_ms: int
    cost_inr: float


class DocumentCostView(BaseModel):
    doc_id: str
    total_cost_inr: float
    by_source: list[CostBySourceView]


class JobUsageView(BaseModel):
    """The LLM spend one of the caller's API jobs has made (S1.3: the eval
    harness's cost per item), priced into INR at read time exactly as
    `DocumentCostView` is. All zeros while the job has made no billed call
    yet."""

    job_id: str
    correlation_id: str
    call_count: int
    input_tokens: int
    output_tokens: int
    duration_ms: int
    total_cost_inr: float
    by_source: list[CostBySourceView]


class UsageEventView(BaseModel):
    """One individual OCR/LLM call for a document (costing feature
    drill-down) -- the raw record `CostBySourceView` aggregates over.
    `kind` is "ocr" or "llm"; `page_count` is 0 for an "llm" event,
    `input_tokens`/`output_tokens` are 0 for an "ocr" event."""

    id: str
    kind: str
    source: str
    model: str
    page_count: int
    input_tokens: int
    output_tokens: int
    duration_ms: int
    stage_run_id: str | None
    correlation_id: str | None
    created_at: datetime
    cost_inr: float


class DocumentUsageEventsView(BaseModel):
    doc_id: str
    events: list[UsageEventView]


class DocumentCostSummaryView(BaseModel):
    """One document's total cost, as one row of the corpus-wide "which
    filings cost the most" listing (costing feature)."""

    doc_id: str
    doc_key: str | None
    filename: str | None
    total_cost_inr: float


class CorpusCostView(BaseModel):
    """`GET /costing`. The dedicated costing dashboard, distinct from
    `GET /analytics` (which mixes pipeline throughput with a `cost_inr`
    column): a corpus-wide total, a breakdown by usage source
    (ocr/semantic_classify/extract_document/ask_agent), and a per-document
    listing sorted by spend descending."""

    total_cost_inr: float
    by_source: list[CostBySourceView]
    by_document: list[DocumentCostSummaryView]
