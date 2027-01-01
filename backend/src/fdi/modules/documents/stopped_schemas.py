"""What admins see and send on the Processing page: the steps that stopped, their Retry, and
the state of the outside services (E2 spec §5.2, §5.3)."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

# A Retry of many takes no more Reports than this at once.
MOST_REPORTS = 100


class StoppedStepOut(BaseModel):
    """`error`: the technical text, without the keys and passwords found in it. `error_cut`:
    it was longer. `being_processed`: other steps of the Report are still at work, so it
    cannot be retried yet."""

    id: str
    doc_id: str
    filename: str | None
    company: str | None
    fiscal_year: str | None
    step: str
    title: str
    kind: str
    problem: str
    attempts: int
    stopped_at: datetime
    error: str | None
    error_cut: bool
    being_processed: bool


class StoppedKindOut(BaseModel):
    kind: str
    label: str
    steps: int
    reports: int


class StoppedStepsOut(BaseModel):
    """`kinds` counts everything that has stopped, whatever `kind` was asked for."""

    steps: list[StoppedStepOut]
    next_cursor: str | None
    kinds: list[StoppedKindOut]


class RetryCostOut(BaseModel):
    """What a Retry of the chosen steps' Reports would cost now. `reports`: those it would ask
    something of. `cost_inr`: the sum of what is known. `unknown_cost`: for how many it is
    not. `not_now`: those that are being processed, or need nothing. `beyond_limit`: those
    past the 100 that are retried at once. `step_ids`: one step of each of the `reports`, to
    send with the Retry. `from_batch`: how many of these were last processed in a Batch, whose
    spending limit does not hold this Retry."""

    reports: int
    cost_inr: float
    unknown_cost: int
    not_now: int
    beyond_limit: int
    step_ids: list[str]
    from_batch: int


class RetryStoppedIn(BaseModel):
    """Either `step_ids` or a `kind`. The cost is accepted for all of them together:
    `accepted_cost_inr` is the sum that was shown, `accepted_unknown_cost` the number of
    Reports whose cost could not be told. Without them only what is free is started."""

    step_ids: list[str] | None = Field(default=None, min_length=1, max_length=MOST_REPORTS)
    kind: str | None = Field(default=None, min_length=1, max_length=32)
    accepted_cost_inr: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    accepted_unknown_cost: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _one_choice(self) -> Self:
        if (self.step_ids is None) == (self.kind is None):
            raise ValueError("send either step_ids or kind")
        return self


RetryOutcome = Literal["started", "added", "joined", "nothing_to_retry", "being_processed",
                       "in_batch", "cost_not_accepted", "gone", "failed"]


class RetriedReportOut(BaseModel):
    """A Retry of it was open already in `added`, which put more steps into it, and in
    `joined`, which had nothing to add. `in_batch`: it is open in a Batch.
    `cost_not_accepted`: it costs more than is left of what was accepted. `failed`: an error
    of FDI's. `doc_id` is null if only the step's id was known. `cost_inr`:
    expected, of what was asked for; null if unknown."""

    doc_id: str | None
    filename: str | None
    outcome: RetryOutcome
    cost_inr: float | None


class RetryStoppedOut(BaseModel):
    """One entry for each Report. `beyond_limit`: how many were not looked at."""

    reports: list[RetriedReportOut]
    beyond_limit: int


class ServiceStateOut(BaseModel):
    """`unavailable_since` and `retry_at` come together, and only while `unavailable`. In
    `not_tried` it was away when a step last needed it, and nothing has tried it since.
    `error`: the technical text of the last failure, while it is not `available`."""

    service: str
    name: str
    state: Literal["available", "unavailable", "being_tried", "not_tried", "not_watched"]
    message: str
    unavailable_since: datetime | None
    retry_at: datetime | None
    steps_waiting: int
    error: str | None
    error_cut: bool


class ServiceStatesOut(BaseModel):
    services: list[ServiceStateOut]
