"""`POST /ask` (RT-8, S7): the supervisor answers one question as an Agent run, admitted
as an API job. Cut out of `fdi.api.routes` (its `router`, the rest of which had
already moved) in Task 17: the body serves research's supervisor graph, so it is
research's route. `fdi.api.app` includes this router where `routes.router` was,
behind the same access-token gate."""

from fastapi import APIRouter, HTTPException, Response, status

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.agents import (
    AgentBudgetDep,
    AgentClientDep,
    AgentGraphsDep,
    AgentRunService,
    AskRequest,
)
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs import JobAccepted, JobDispatcherDep, RateLimitsDep
from fdi.modules.jobs import submit_job as _submit_job
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.observability.correlation import CorrelationIdDep

router = APIRouter()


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
