"""Requests and replies of the Batch routes (`/api/v1/batches`), which are for admins."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

from fdi.modules.documents.schemas import ProcessingOut

# So many Reports are locked at once while they are added.
MAX_REPORTS_AT_ONCE: Final = 100
# So many Reports of a Batch are shown at once, unless the request asks for another number.
REPORTS_PER_PAGE: Final = 50

BatchName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
# What numeric(12, 4) holds.
SpendingLimit = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=4)]


class BatchIn(BaseModel):
    name: BatchName
    spending_limit_inr: SpendingLimit


class BatchPatchIn(BaseModel):
    name: BatchName | None = None
    spending_limit_inr: SpendingLimit | None = None

    @model_validator(mode="after")
    def _changes_something(self) -> Self:
        if self.name is None and self.spending_limit_inr is None:
            raise ValueError("give a name or a spending limit")
        return self


class BatchReportsIn(BaseModel):
    doc_ids: list[Annotated[str, StringConstraints(min_length=1, max_length=36)]] = Field(
        min_length=1, max_length=MAX_REPORTS_AT_ONCE)


class OutcomesOut(BaseModel):
    """How many Reports of the Batch ended how. `cancelled`: the Report was deleted."""

    unfinished: int = 0
    complete: int = 0
    with_gaps: int = 0
    stopped: int = 0
    cancelled: int = 0


class BatchOut(BaseModel):
    """`spent_inr` counts what was paid for in the Batch, also for deleted Reports.
    `estimated_ocr_inr`: what reading the PDFs that are still to be read will cost. Until one
    is sent to Azure nobody has counted its pages, and it is taken to have 500.
    `more_needed_inr`: by about how much the limit of a paused Batch must be raised before it
    can pay for its next step, as it is used up or the next PDF does not fit.
    Null if it need not be."""

    id: str
    name: str
    owner_id: str
    status: Literal["draft", "running", "paused", "finished"]
    pause_reason: Literal["person", "spending_limit"] | None
    spending_limit_inr: float
    spent_inr: float
    estimated_ocr_inr: float
    more_needed_inr: float | None
    outcomes: OutcomesOut
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class BatchFailureOut(BaseModel):
    """A step whose last attempt failed. `kind` is no technical text."""

    step: str
    kind: str


class BatchReportOut(BaseModel):
    """`doc_id` and `processing` are null once the Report is deleted, and `outcome` while it is
    unfinished. `minutes`: from the start of its first step, a pause included. `outcome`,
    `minutes`, `cost_inr` and `failures` are of the Batch; `processing` is the Report's status
    now, whoever asked for it, but a Retry it offers is the Batch's."""

    doc_id: str | None
    filename: str | None
    outcome: Literal["complete", "with_gaps", "stopped", "cancelled"] | None
    minutes: float | None
    cost_inr: float
    failures: list[BatchFailureOut]
    processing: ProcessingOut | None


class BatchDetailOut(BatchOut):
    """`reports`: one page of them, in the order they were added. How many there are in all
    is the sum of `outcomes`."""

    reports: list[BatchReportOut]


class BatchListOut(BaseModel):
    batches: list[BatchOut]
    total: int


class RefusedReportOut(BaseModel):
    doc_id: str
    reason: str


class BatchReportsOut(BaseModel):
    added: list[str]
    refused: list[RefusedReportOut]
