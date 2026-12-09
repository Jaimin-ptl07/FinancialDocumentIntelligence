"""evaluation's request and response views: `/eval` and the leaderboard (cut out
of `fdi.api.schemas`; `EvalResultView` is also the body of a succeeded `eval`
job), and the registry's draft-eval routes (cut out of their router)."""

from pydantic import BaseModel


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


class EvalIn(BaseModel):
    include_judge: bool = False


class EvalAcceptedOut(BaseModel):
    eval_id: str
    estimate_inr: float


class EvalEstimateOut(BaseModel):
    """What an eval of the draft would cost, before it is started:
    `estimate_inr` (0 with no recent history to average -- unknown, not
    free), what is left of the caller's daily spend cap (None: no cap), and
    the plan's item count. `eval_needed` False: a review-only operation."""

    estimate_inr: float
    remaining_cap_inr: float | None
    eval_needed: bool
    items: int
