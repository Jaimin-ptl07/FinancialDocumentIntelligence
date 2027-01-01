"""`POST /eval` and `GET /datasets/{name}/leaderboard` (T5): queue one
candidate against one dataset version as an `eval` API job, and rank the
candidates' latest runs. `fdi.api.router.include_routers` includes this
router at its original position, behind the access-token gate."""

from fastapi import APIRouter, HTTPException, Query, Response, status

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.evaluation.dependencies import CandidatesDep
from fdi.modules.evaluation.repositories.eval_runs import EvalRepository
from fdi.modules.evaluation.schemas import EvalRequest, LeaderboardEntry, LeaderboardView
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs import IdempotencyDep, JobAccepted, JobDispatcherDep, RateLimitsDep
from fdi.modules.jobs import submit_job as _submit_job
from fdi.observability.correlation import CorrelationIdDep

router = APIRouter()


@router.post("/eval", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted)
async def run_eval_endpoint(
    body: EvalRequest,
    session: SessionDep,
    candidates: CandidatesDep,
    dispatcher: JobDispatcherDep,
    limits: RateLimitsDep,
    response: Response,
    user_id: CurrentUserDep,
    correlation_id: CorrelationIdDep,
    idempotency: IdempotencyDep,
) -> JobAccepted | Response:
    """Queue one candidate against one dataset version (T5); the job's
    result is `{run_id, aggregate}`. An unknown candidate is refused here;
    a missing dataset surfaces as the failed job's error."""
    if body.candidate not in candidates.all():
        raise HTTPException(status_code=404, detail=f"candidate {body.candidate!r} not found")
    if (again := await idempotency.replay(session, body)) is not None:
        return again.response()
    return await _submit_job(
        session, dispatcher, limits, response, user_id=user_id, kind="eval",
        params=body.model_dump(), correlation_id=correlation_id,
        idempotency=idempotency,
    )


@router.get("/datasets/{name}/leaderboard", response_model=LeaderboardView)
async def leaderboard_endpoint(
    name: str, session: SessionDep, metric: str = Query(default="exact_match")
) -> LeaderboardView:
    rows = await EvalRepository(session).leaderboard(name, metric)
    return LeaderboardView(
        leaderboard=[
            LeaderboardEntry(candidate=c, version=v, aggregate=a) for (c, v, a) in rows
        ]
    )
