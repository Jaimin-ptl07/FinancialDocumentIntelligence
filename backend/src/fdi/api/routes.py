"""HTTP surface."""

import contextlib
from collections.abc import Awaitable, Callable

import sqlalchemy
import structlog
from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Response,
    status,
)

from fdi.api.evaluation_deps import CandidatesDep
from fdi.api.schemas import (
    EvalRequest,
    LeaderboardEntry,
    LeaderboardView,
    ReadyView,
)
from fdi.infrastructure.broker.health import check_broker
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.agents.dependencies import AgentBudgetDep, AgentClientDep, AgentGraphsDep
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.agents.schemas import AskRequest
from fdi.modules.documents import StoreDep
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs import (
    JobAccepted,
    JobDispatcherDep,
    RateLimitsDep,
)
from fdi.modules.jobs import submit_job as _submit_job
from fdi.modules.research.supervisor.graph import SUPERVISOR_GRAPH
from fdi.observability.correlation import CorrelationIdDep
from fdi.platform.config import get_settings
from fdi.platform.db.repository import EvalRepository

log = structlog.get_logger(__name__)

# TWO routers, one gate. Everything on `router` is protected: app.py includes
# it with the access-token dependency, so "every route except /health, /ready
# and /auth/* needs a token" (ADR-0002) is enforced at the include site, not
# by each route remembering. /health and /ready live on `public_router`
# because infrastructure probes must never depend on credentials -- an
# unauthenticated kubelet restarting the API is worse than any hole the probe
# could leak.
router = APIRouter()
public_router = APIRouter()
# The protected routes were one router, interleaved with documents', companies',
# retrieval's and extraction's routes (Tasks 10, 11, 13, 14). app.py includes, in
# order: documents' `ping_router` (/ping-job), jobs' `GET /jobs`, the app-level job
# status/result routes (`fdi.api.routers.job_results`), documents'
# `staleness_router`, then `eval_router` (/eval, the leaderboard), documents'
# `intake_router`, companies' erase router (DELETE /documents/{id}), documents'
# `router`, retrieval's `search_router` (/search, /retrieve/vector), companies'
# entities router (POST /entities/resolve), retrieval's `rt_router`
# (/entities/{doc_key}/timeline .. /documents/{doc_id}/graph/reading-order), then
# `router` (/ask), extraction's schema-document router (/extract/document ..
# /schema/validate), the app-level `/analytics` (`fdi.api.routers.analytics`), then
# documents' `costing_router` -- the order the single router registered them in. All are
# gated by the same include-site dependency.
eval_router = APIRouter()


@public_router.get("/health")
async def health() -> dict[str, str]:
    """Liveness only. Must never touch a backend, or a DB blip restarts the API.

    Takes no `SessionDep`/`StoreDep` *by construction*, which is the only thing
    that actually enforces this -- a dependency here would open a connection
    before the body ran, and the body would still look backend-free.
    """
    return {"status": "ok"}


async def _probe(name: str, check: Callable[[], Awaitable[object]]) -> bool:
    """Run one readiness check. Never raises; a probe that can raise cannot report.

    The `log` call is suppressed for the same reason `api.errors._unhandled`
    suppresses its own: an unconfigured structlog renders through rich, which is
    unencodable on cp1252 stdout, and the UnicodeEncodeError would escape this
    `except` and turn a clean 503 into a bodyless 500 -- i.e. the endpoint whose
    entire job is to report the outage becomes a second outage. This is the only
    class of place that earns the suppression: `/ready` and the 500 handler are
    the two responses that ARE the diagnostic. `pipeline.queued` below is
    deliberately NOT suppressed -- a broken logger on the normal path should be
    loud.

    `warning` + `repr`, not `exception`: an orchestrator polls /ready every few
    seconds, so a full traceback per poll against a down backend is a log flood
    that buries the first one -- which is the only one that says when it started.
    """
    try:
        await check()
        return True
    except Exception as exc:
        with contextlib.suppress(Exception):
            log.warning(f"ready.{name}_failed", error=repr(exc))
        return False


@public_router.get("/ready", response_model=ReadyView)
async def ready(session: SessionDep, store: StoreDep, response: Response) -> ReadyView:
    """Readiness: can this instance actually serve traffic?

    All three backends are probed because /ping-job needs all three: it writes a
    row, the worker reads the bucket, and the publish goes to the broker. A
    `broker=True` literal -- which is what this endpoint shipped as -- is not a
    cheap approximation of that, it is a field that reports success without
    looking, on the one endpoint whose only product is the looking.
    """
    postgres_ok = await _probe(
        "postgres", lambda: session.execute(sqlalchemy.text("SELECT 1"))
    )
    s3_ok = await _probe("s3", store.ensure_bucket)
    broker_ok = await _probe("broker", lambda: check_broker(get_settings().broker_url))

    view = ReadyView(postgres=postgres_ok, s3=s3_ok, broker=broker_ok)
    if not (postgres_ok and s3_ok and broker_ok):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return view


@eval_router.post("/eval", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted)
async def run_eval_endpoint(
    body: EvalRequest,
    session: SessionDep,
    candidates: CandidatesDep,
    dispatcher: JobDispatcherDep,
    limits: RateLimitsDep,
    response: Response,
    user_id: CurrentUserDep,
    correlation_id: CorrelationIdDep,
) -> JobAccepted:
    """Queue one candidate against one dataset version (T5); the job's
    result is `{run_id, aggregate}`. An unknown candidate is refused here;
    a missing dataset surfaces as the failed job's error."""
    if body.candidate not in candidates.all():
        raise HTTPException(status_code=404, detail=f"candidate {body.candidate!r} not found")
    return await _submit_job(
        session, dispatcher, limits, response, user_id=user_id, kind="eval",
        params=body.model_dump(), correlation_id=correlation_id,
    )


@eval_router.get("/datasets/{name}/leaderboard", response_model=LeaderboardView)
async def leaderboard_endpoint(
    name: str, session: SessionDep, metric: str = Query(default="exact_match")
) -> LeaderboardView:
    rows = await EvalRepository(session).leaderboard(name, metric)
    return LeaderboardView(
        leaderboard=[
            LeaderboardEntry(candidate=c, version=v, aggregate=a) for (c, v, a) in rows
        ]
    )


# --------------------------------------------------------------------------
# RT-8: POST /ask -- the retrieval agent. Plans over TOOL_SCHEMAS (every
# RT-2..RT-7/SP-16 tool registered via fdi.modules.agents.tools.retrieval), executes
# against the SAME injected services /retrieve, /graph/*, /entities/* use,
# and returns a cited answer. 503s ONLY when agent_client is unconfigured --
# an unconfigured embedder/vector_store/graph_store degrades tool-by-tool
# (design spec decision 10), not at the route.
# --------------------------------------------------------------------------


@router.post("/ask", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted)
async def ask(
    body: AskRequest,
    session: SessionDep,
    agent_client: AgentClientDep,
    dispatcher: JobDispatcherDep,
    budget: AgentBudgetDep,
    graphs: AgentGraphsDep,
    limits: RateLimitsDep,
    response: Response,
    user_id: CurrentUserDep,
    correlation_id: CorrelationIdDep,
) -> JobAccepted:
    """Queue the agent (T5); poll GET /jobs/{id}, read /result.

    Since S6 the work is an Agent run (`ask` graph) on the agent runtime:
    the job and the run commit together, the run is what is dispatched, and
    the run moves the job to its terminal status with the same result body.
    The run itself is readable at /api/v1/agent-runs (its id is not in this
    202 -- the contract is unchanged; list your runs to find it)."""
    if agent_client is None:
        raise HTTPException(
            status_code=503,
            detail="ask is not configured: missing agent_client (set FDI_GPT_ENDPOINT/FDI_GPT_KEY)",
        )
    # S7: the supervisor (plan, research, verify, answer) serves /ask.
    spec = graphs[SUPERVISOR_GRAPH]

    async def enqueue(job_id: str) -> str:
        submitted = await AgentRunService.submit(
            session, spec, user_id=user_id, request=body.question,
            params=body.model_dump(exclude_none=True), base_budget=budget,
            correlation_id=correlation_id, api_job_id=job_id, spend_cap=limits.spend,
        )
        return submitted.outbox_id

    return await _submit_job(
        session, dispatcher, limits, response, user_id=user_id, kind="ask",
        params=body.model_dump(), correlation_id=correlation_id, enqueue=enqueue,
    )
