"""Request-scoped dependencies. The engine is owned by lifespan, never by a module."""

from collections.abc import AsyncIterator, Mapping
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from minio import Minio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.api.limits import RateLimits
from fdi.core.agent_runtime import Budget
from fdi.pipeline.agent import AgentClient
from fdi.pipeline.agent_runs import GraphSpec
from fdi.pipeline.dispatch import FactProjectionDispatcher, StageDispatcher
from fdi.pipeline.embeddings import EmbeddingClient
from fdi.pipeline.evaluation import CandidateRegistry
from fdi.pipeline.extractor import ExtractorClient
from fdi.pipeline.graphstore import GraphStore
from fdi.pipeline.llm_ports import UsageLedger, UsageLedgerFactory
from fdi.pipeline.llm_registry import LlmRegistry
from fdi.pipeline.outbox import OutboxDispatcher
from fdi.pipeline.resolver import DagResolver
from fdi.pipeline.vectorstore import VectorStore
from fdi.platform.db.models import AppUser
from fdi.platform.obs.logging import get_correlation_id as _get_bound_correlation_id
from fdi.platform.storage.artifact_store import ArtifactStore


def get_correlation_id() -> str:
    """The id `CorrelationIdMiddleware` bound for this request.

    Raises rather than returning `""`. `get_correlation_id()` returns the empty
    string when unbound, never None -- so the obvious call site writes a `str`
    that satisfies the repository's signature, satisfies mypy, and means nothing,
    and `ix_jobs_correlation_id` collects one entry shared by every context-less
    job. There are three ways to spell "absent" (NULL, "", a real id) and only
    one of them any type checker objects to.

    An empty id here is a wiring bug -- the middleware is missing -- so it fails
    loudly as a 500 with a traceback naming this function, instead of quietly
    poisoning a column that a later index scan will have to be trusted.
    """
    correlation_id = _get_bound_correlation_id()
    if not correlation_id:
        raise RuntimeError(
            "No correlation id bound for this request. CorrelationIdMiddleware "
            "must be installed on the app -- see fdi.api.app.create_app."
        )
    return correlation_id


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory = request.app.state.session_factory
    async with factory() as session:
        yield session


def get_store(request: Request) -> ArtifactStore:
    store: ArtifactStore = request.app.state.artifact_store
    return store


def get_minio(request: Request) -> Minio:
    client: Minio = request.app.state.minio
    return client


def get_dispatcher(request: Request) -> StageDispatcher:
    """The dispatcher built in lifespan, which is the only thing that knows the task.

    `api` may not import `fdi.workers`, so the route cannot reach the task itself.
    It asks for a StageDispatcher and stays ignorant of what is inside it -- which
    is also what lets the route be tested without a broker.
    """
    dispatcher: StageDispatcher = request.app.state.dispatcher
    return dispatcher


def get_facts_dispatcher(request: Request) -> FactProjectionDispatcher | None:
    """The Financial fact re-projection publisher (S5), or None in an app
    built without one."""
    dispatcher = getattr(request.app.state, "facts_dispatcher", None)
    return dispatcher if isinstance(dispatcher, FactProjectionDispatcher) else None


def get_job_dispatcher(request: Request) -> OutboxDispatcher:
    """The outbox publisher for API jobs and Agent runs (T5, S6), built in
    lifespan beside `dispatcher` and for the same reason: only the
    composition root may name the tasks."""
    job_dispatcher: OutboxDispatcher = request.app.state.job_dispatcher
    return job_dispatcher


def get_agent_budget(request: Request) -> Budget:
    """Configuration's Agent run budget (S6): each run snapshots its own."""
    budget: Budget = request.app.state.agent_budget
    return budget


def get_agent_graphs(request: Request) -> dict[str, GraphSpec]:
    graphs: dict[str, GraphSpec] = request.app.state.agent_graphs
    return graphs


def get_run_event_notifier(request: Request) -> object | None:
    """The Postgres LISTEN fan-out SSE streams wait on, or None (poll only)."""
    return getattr(request.app.state, "run_event_notifier", None)


def get_llm_registry(request: Request) -> LlmRegistry | None:
    """The process's prompt and model resolver (registry R5), or None in an
    app built without one (the in-code prompts and the client's model)."""
    registry = getattr(request.app.state, "llm_registry", None)
    return registry if isinstance(registry, LlmRegistry) else None


def get_rate_limits(request: Request) -> RateLimits:
    """The per-Invitee limits (T7), built in lifespan around one Redis client."""
    limits: RateLimits = request.app.state.rate_limits
    return limits


def get_resolver(request: Request) -> DagResolver:
    """The resolver built in lifespan from `REGISTRY.all()`.

    Built once, in lifespan, rather than per-request: the registry is
    populated once (when `fdi.workers.tasks` is imported) and does not
    change over the process lifetime, so re-resolving the topology on every
    request would be pure waste.
    """
    resolver: DagResolver = request.app.state.resolver
    return resolver


def get_session_factory(request: Request) -> "async_sessionmaker[AsyncSession]":
    """The same factory `get_session` opens requests off of, exposed directly.

    `run_evaluation` needs a `session_factory` rather than a single session
    because it opens its own `async with session_factory()` block to scope
    the eval-run's commit -- a route-scoped `SessionDep` would tie that
    transaction to the request's lifetime instead.
    """
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    return factory


def get_candidates(request: Request) -> CandidateRegistry:
    """The registry lifespan populated by importing `fdi.pipeline.candidates`."""
    candidates: CandidateRegistry = request.app.state.candidates
    return candidates


def get_embedder(request: Request) -> EmbeddingClient | None:
    embedder: EmbeddingClient | None = request.app.state.embedder
    return embedder


def get_vector_store(request: Request) -> VectorStore | None:
    vector_store: VectorStore | None = request.app.state.vector_store
    return vector_store


def get_erase_services(request: Request) -> Mapping[str, object]:
    """The clients a Report's erase hooks read (R3.4), keyed by name: the
    erase routes pass this through instead of naming another module's
    store. `vector_store` is None when Milvus is unconfigured."""
    return {"vector_store": get_vector_store(request)}


def get_entity_threshold(request: Request) -> float:
    threshold: float = request.app.state.entity_threshold
    return threshold


def get_graph_store(request: Request) -> GraphStore:
    graph_store: GraphStore = request.app.state.graph_store
    return graph_store


def get_agent_client(request: Request) -> AgentClient | None:
    agent_client: AgentClient | None = request.app.state.agent_client
    return agent_client


def get_extractor_client(request: Request) -> ExtractorClient | None:
    extractor_client: ExtractorClient | None = request.app.state.extractor_client
    return extractor_client


def get_extraction_schema_path(request: Request) -> str:
    path: str = request.app.state.extraction_schema_path
    return path


SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_usage_ledger(request: Request, session: SessionDep) -> UsageLedger:
    """The usage ledger (R21.1), bound to THIS request's session so a row it
    writes commits with the route's other writes. The composition root sets
    `app.state.usage_ledger` (usage's `UsageRepository`)."""
    factory: UsageLedgerFactory = request.app.state.usage_ledger
    return factory(session)


def _access_token_user(request: Request) -> str:
    """`fdi.api.auth.require_access_token`, imported at call time: `auth`
    imports this module (`SessionDep`), so a module-level import here would
    be circular."""
    from fdi.api.auth import require_access_token

    return require_access_token(request)


async def require_admin(
    session: SessionDep, user_id: Annotated[str, Depends(_access_token_user)]
) -> str:
    """The caller's id when they are an admin (`app_user.is_admin`), else a
    403. Read from the database on every request, not from the token: an
    admin flag revoked, or the account deactivated, takes effect at once."""
    user = await session.get(AppUser, user_id)
    if user is None or not user.is_admin or not user.active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="This is for admins only.")
    return user_id


# The caller's id, for admin-only routes (the prompt and model registry).
AdminUserDep = Annotated[str, Depends(require_admin)]
StoreDep = Annotated[ArtifactStore, Depends(get_store)]
CorrelationIdDep = Annotated[str, Depends(get_correlation_id)]
DispatcherDep = Annotated[StageDispatcher, Depends(get_dispatcher)]
JobDispatcherDep = Annotated[OutboxDispatcher, Depends(get_job_dispatcher)]
AgentBudgetDep = Annotated[Budget, Depends(get_agent_budget)]
AgentGraphsDep = Annotated[dict[str, GraphSpec], Depends(get_agent_graphs)]
RunEventNotifierDep = Annotated[object | None, Depends(get_run_event_notifier)]
FactsDispatcherDep = Annotated[FactProjectionDispatcher | None, Depends(get_facts_dispatcher)]
RateLimitsDep = Annotated[RateLimits, Depends(get_rate_limits)]
ResolverDep = Annotated[DagResolver, Depends(get_resolver)]
SessionFactoryDep = Annotated["async_sessionmaker[AsyncSession]", Depends(get_session_factory)]
CandidatesDep = Annotated[CandidateRegistry, Depends(get_candidates)]
EmbedderDep = Annotated[EmbeddingClient | None, Depends(get_embedder)]
VectorStoreDep = Annotated[VectorStore | None, Depends(get_vector_store)]
EraseServicesDep = Annotated[Mapping[str, object], Depends(get_erase_services)]
EntityThresholdDep = Annotated[float, Depends(get_entity_threshold)]
GraphStoreDep = Annotated[GraphStore, Depends(get_graph_store)]
AgentClientDep = Annotated[AgentClient | None, Depends(get_agent_client)]
UsageLedgerDep = Annotated[UsageLedger, Depends(get_usage_ledger)]
ExtractorClientDep = Annotated[ExtractorClient | None, Depends(get_extractor_client)]
LlmRegistryDep = Annotated[LlmRegistry | None, Depends(get_llm_registry)]
ExtractionSchemaPathDep = Annotated[str, Depends(get_extraction_schema_path)]