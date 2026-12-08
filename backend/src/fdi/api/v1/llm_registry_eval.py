"""`/api/v1/admin/llm-registry`: the draft eval routes of the prompt and
model registry's admin API (LLMOps Phase 2 R4/R5; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.5
to 5.7).

`POST /{kind}/{name}/draft/eval` queues the eval of a draft and
`GET /{kind}/{name}/draft/eval/estimate` prices it. They left
`fdi.modules.llmops.router` (R3.3) because the eval (`fdi.pipeline.llm_eval`)
runs the stages, the supervisor and the scoring, so it sits above the
registry. Same prefix and tags as the registry's routers; `fdi.api.v1`
includes this router between the registry's `router` and its `gate_router`,
the position these routes were always registered at.

Admin only (`AdminUserDep`). A refusal maps to HTTP as on the registry's
routes, plus `EvalRejected` 409 with the reason as the detail.
"""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from fdi.api.jobs_deps import JobDispatcherDep
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.audit import audited
from fdi.modules.identity import AdminUserDep
from fdi.modules.llmops.domain.gate import EVAL_FOR
from fdi.modules.llmops.router import KindPath, _draft_of, _refuse_in_prod
from fdi.modules.llmops.router import _Refusal as _RegistryRefusal
from fdi.modules.llmops.router import _refused as _registry_refused
from fdi.pipeline.llm_eval import (
    EVAL_STARTED,
    EvalRejected,
    operation_of,
    plan_and_estimate,
    remaining_cap_inr,
    start_eval,
)
from fdi.platform.config import get_settings

router = APIRouter(prefix="/admin/llm-registry", tags=["llm-registry"])

_Refusal = (*_RegistryRefusal, EvalRejected)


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


def _refused(exc: Exception) -> HTTPException:
    if isinstance(exc, EvalRejected):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    return _registry_refused(exc)


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


@router.post("/{kind}/{name}/draft/eval", response_model=EvalAcceptedOut,
             status_code=status.HTTP_202_ACCEPTED)
@audited(EVAL_STARTED)
async def start_draft_eval(kind: KindPath, name: str, body: EvalIn, session: SessionDep,
                           user_id: AdminUserDep,
                           dispatcher: JobDispatcherDep) -> EvalAcceptedOut:
    """Queue the eval of the draft (one at a time; 409 for a review-only
    operation, over the spend cap, or in prod). Follow it at
    `/evals/{eval_id}`."""
    settings = get_settings()
    _refuse_in_prod(settings)
    try:
        row = await _draft_of(session, kind, name)
        started = await start_eval(session, draft_row_id=row.id, kind=kind,
                                   include_judge=body.include_judge, user_id=user_id,
                                   settings=settings)
    except _Refusal as exc:
        raise _refused(exc) from exc
    accepted = EvalAcceptedOut(eval_id=started.run.id,
                               estimate_inr=float(started.run.estimate_inr or 0))
    await session.commit()
    await dispatcher.flush([started.outbox_id])
    return accepted


@router.get("/{kind}/{name}/draft/eval/estimate", response_model=EvalEstimateOut)
async def estimate_draft_eval(
    kind: KindPath, name: str, session: SessionDep, user_id: AdminUserDep,
    include_judge: Annotated[bool, Query()] = False,
) -> EvalEstimateOut:
    """The eval's cost estimate and the caller's remaining spend cap, as
    `start_eval` computes them (no eval is started)."""
    settings = get_settings()
    try:
        row = await _draft_of(session, kind, name)
        covering = EVAL_FOR.get(operation_of(kind, row))
        remaining = await remaining_cap_inr(session, user_id, settings)
        if covering is None:
            return EvalEstimateOut(estimate_inr=0.0, remaining_cap_inr=_round(remaining),
                                   eval_needed=False, items=0)
        plan, estimate = await plan_and_estimate(session, covering,
                                                 include_judge=include_judge,
                                                 settings=settings)
    except _Refusal as exc:
        raise _refused(exc) from exc
    items = plan.get("items")
    return EvalEstimateOut(estimate_inr=round(estimate, 2),
                           remaining_cap_inr=_round(remaining), eval_needed=True,
                           items=len(items) if isinstance(items, list) else 0)
