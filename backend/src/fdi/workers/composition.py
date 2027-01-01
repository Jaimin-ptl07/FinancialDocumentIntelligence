"""The worker's composition seam (S6): one place that turns Settings into the
clients and services a task runs with -- shared by stage, job and agent tasks.

Before S6 each task body built its own engine, store and six clients inline,
each in its own order with its own omissions. Now every task opens
`task_runtime(...)` inside its own event loop (rule 4 in tasks.py: nothing
pooled survives fork), and reads what it needs from it. Client construction
stays inert (`from_settings` makes no network call), so building all of them
for a task that uses two costs nothing measurable.

Keyword overrides let tests inject containers; production passes none and
reads Settings.

It is also the boot wiring (R3.2): importing this module registers every job
kind's handler with the job runner, every outbox topic's stale sweeper with
the relay (in this order: agent runs, API jobs, then the steps of Reports) and the built-in eval
candidates, and every Report erase hook (R3.4: the vector delete, then the
facts rebuild -- the order an erase always ran them in). The worker, the
relay CLI and the API (through `fdi.workers.tasks`) all import it, so the
registries are filled once per process.

It collects every module's stages, too:
importing each module's `stages` package registers its built-in stages into
documents' stage registry, so any process that imports this module -- the
worker, the relay, the API through `fdi.workers.tasks` -- has the full DAG.
Registration order does not reach behaviour: `DagResolver` orders stages by
(depth, name), never by registration.

It also assembles the prompt catalogue (R3.3), `ALL_PROMPTS`: every module's
`PROMPTS`, in the order the registry has always seeded them. The registry
(`seed_registry`, `fallback_versions`) and the agent runtime
(`code_versions`) take it as an argument instead of importing it.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from minio import Minio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.core.config import Settings, get_settings
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.infrastructure.embeddings.bge import BgeEmbeddingClient
from fdi.infrastructure.ocr.azure import AzureOcrClient
from fdi.infrastructure.storage.artifact_store import ArtifactStore, build_store_client
from fdi.infrastructure.storage.parsed_cache import process_cache
from fdi.modules.agents import prompts as agent_prompts
from fdi.modules.agents.infrastructure.azure_agent import AzureOpenAIAgentClient
from fdi.modules.agents.ports import AgentClient
from fdi.modules.agents.runtime import ask
from fdi.modules.agents.runtime import runs as agent_runs
from fdi.modules.companies import ERASE_HOOKS
from fdi.modules.companies import (
    stages as companies_stages,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents import DispatchLimits, RetryRules, sweep_lost_steps
from fdi.modules.documents import (
    stages as documents_stages,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.domain import semantic
from fdi.modules.documents.infrastructure.azure_semantic import AzureOpenAIClient
from fdi.modules.evaluation import (
    CANDIDATES,
    CandidateRegistry,
    EvalServices,
    register_candidates,
)
from fdi.modules.evaluation.domain import judge
from fdi.modules.evaluation.services import eval_run as eval_service
from fdi.modules.evaluation.services.llm_eval import job as llm_eval
from fdi.modules.extraction.domain import extractor as core_extractor
from fdi.modules.extraction.infrastructure.azure_extractor import AzureOpenAIExtractorClient
from fdi.modules.extraction.services import execution as extraction_runs
from fdi.modules.extraction.services.extractor.prompting import ExtractorClient
from fdi.modules.facts import register_erase_hooks as register_facts_erase_hooks
from fdi.modules.facts import (
    stages as facts_stages,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.facts.domain.fog import mapping as fog_mapping
from fdi.modules.jobs import (
    JOB_HANDLERS,
    STALE_SWEEPERS,
    TOPIC_API_JOB,
    JobRuntime,
    register_stale_sweeper,
    sweep_stale_jobs,
)
from fdi.modules.llmops import LlmRegistry
from fdi.modules.research.services import reports as research_reports
from fdi.modules.retrieval import EmbeddingClient, GraphStore, VectorStore
from fdi.modules.retrieval import register_erase_hooks as register_vector_erase_hooks
from fdi.modules.retrieval import (
    stages as retrieval_stages,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.retrieval.infrastructure.milvus import MilvusVectorStore
from fdi.modules.retrieval.infrastructure.postgres_graph import PostgresGraphStore
from fdi.shared.llm.call import Prompt

# Every Prompt in the codebase -- the nine agent prompts, then extraction's,
# the FOG mapping's, the judge's, semantic classification's and /ask's -- for
# the prompt registry's seeding (R1, #117) and the in-code fallback pin.
ALL_PROMPTS: tuple[Prompt, ...] = (
    *agent_prompts.PROMPTS,
    *core_extractor.PROMPTS,
    *fog_mapping.PROMPTS,
    *judge.PROMPTS,
    *semantic.PROMPTS,
    *ask.PROMPTS,
)


def make_minio(settings: Settings) -> Minio:
    return build_store_client(settings)


@dataclass(frozen=True)
class Clients:
    """Every external client a task may use; None when unconfigured. The
    graph store is never None: it lives in Postgres (ADR-0026), which every
    task already has."""

    ocr: object | None
    semantic: object | None
    embedder: EmbeddingClient | None
    graph_store: GraphStore
    vector_store: VectorStore | None
    agent: AgentClient | None
    extractor: ExtractorClient | None

    @classmethod
    def from_settings(
        cls, settings: Settings, session_factory: "async_sessionmaker[AsyncSession]"
    ) -> "Clients":
        return cls(
            ocr=AzureOcrClient.from_settings(settings),
            semantic=AzureOpenAIClient.from_settings(settings),
            embedder=BgeEmbeddingClient.from_settings(settings),
            graph_store=PostgresGraphStore(session_factory),
            vector_store=MilvusVectorStore.from_settings(settings),
            agent=AzureOpenAIAgentClient.from_settings(settings),
            extractor=AzureOpenAIExtractorClient.from_settings(settings),
        )

    def stage_services(self) -> dict[str, object]:
        """The `services` mapping stages read, keyed as they expect; an
        unconfigured client is simply absent."""
        named = {
            "ocr": self.ocr, "semantic": self.semantic, "embedder": self.embedder,
            "graph_store": self.graph_store, "vector_store": self.vector_store,
            "extractor": self.extractor,
        }
        return {k: v for k, v in named.items() if v is not None}


@dataclass(frozen=True)
class TaskRuntime:
    settings: Settings
    engine: AsyncEngine
    session_factory: "async_sessionmaker[AsyncSession]"
    store: ArtifactStore
    clients: Clients
    database_url: str


@asynccontextmanager
async def task_runtime(
    *,
    db_url: str | None = None,
    client: Minio | None = None,
    store_bucket: str | None = None,
    ensure_bucket: bool = True,
) -> AsyncIterator[TaskRuntime]:
    """Engine, store and clients for one task, on the task's own loop. The
    engine is disposed on exit."""
    settings = get_settings()
    database_url = db_url or settings.database_url
    engine = make_engine(database_url)
    try:
        store = ArtifactStore(client or make_minio(settings),
                              bucket=store_bucket or settings.s3_bucket,
                              cache=process_cache())
        if ensure_bucket:
            await store.ensure_bucket()
        session_factory = make_session_factory(engine)
        yield TaskRuntime(
            settings=settings, engine=engine, session_factory=session_factory,
            store=store, clients=Clients.from_settings(settings, session_factory),
            database_url=database_url,
        )
    finally:
        await engine.dispose()


@dataclass(frozen=True)
class JobServices:
    """Everything a job may need. Clients are optional exactly as they are on
    the API: an unconfigured one fails the job that needs it, nothing else.

    Built per job by the worker (`fdi.workers.tasks`) and by the tests from
    fakes. Each kind's handler reads its own slice of it, declared as a
    Protocol next to the handler (checked below)."""

    session_factory: "async_sessionmaker[AsyncSession]"
    store: ArtifactStore
    embedder: EmbeddingClient | None
    vector_store: VectorStore | None
    agent_client: AgentClient | None
    extractor_client: ExtractorClient | None
    candidates: CandidateRegistry
    # The job lease (see fdi.modules.jobs.service): renewed every quarter of it.
    lease_seconds: int = 120
    # Registry R2: an Extraction run pins its prompt and model versions from
    # it at start; None reads with the in-code prompts and the client's model.
    llm_registry: LlmRegistry | None = None
    # Registry R4: what an `llm_eval` job runs with; None fails such a job.
    llm_eval: EvalServices | None = None


def _job_services_serve_every_handler(services: JobServices) -> tuple[object, ...]:
    """Never called: mypy checks here that `JobServices` provides the slice
    each registered handler reads."""
    runtime: JobRuntime = services
    asking: ask.AskJobServices = services
    running: extraction_runs.ExtractionJobServices = services
    evaluating: eval_service.EvalJobServices = services
    llm_evaluating: llm_eval.LlmEvalJobServices = services
    return runtime, asking, running, evaluating, llm_evaluating


def _register_job_handlers() -> None:
    """Every job kind, registered by the module that owns it."""
    ask.register_job_handlers(JOB_HANDLERS)
    eval_service.register_job_handlers(JOB_HANDLERS)
    extraction_runs.register_job_handlers(JOB_HANDLERS)
    research_reports.register_job_handlers(JOB_HANDLERS)
    llm_eval.register_job_handlers(JOB_HANDLERS)


def _register_stale_sweepers() -> None:
    """In this order: a cancelled run fails its API job before the API-job
    sweep looks for stale jobs -- the order the sweep always ran in."""
    agent_runs.register_stale_sweepers(STALE_SWEEPERS)
    register_stale_sweeper(TOPIC_API_JOB, sweep_stale_jobs)
    register_stale_sweeper("step", _sweep_steps)


async def _sweep_steps(s: AsyncSession, _agent_lease_seconds: int) -> int:
    """Steps have a lease of their own, apart from the one the relay sweeps with."""
    settings = get_settings()
    return await sweep_lost_steps(
        s, settings.step_lease_seconds, limits=DispatchLimits.from_settings(settings),
        rules=RetryRules.from_settings(settings))


def _register_erase_hooks() -> None:
    """In this order: erasing a Report deletes its vectors before its row
    (inside the caller's transaction), then, once that committed, re-derives
    its Company's facts -- the order the erase always ran in."""
    register_vector_erase_hooks(ERASE_HOOKS)
    register_facts_erase_hooks(ERASE_HOOKS)


_register_job_handlers()
_register_stale_sweepers()
register_candidates(CANDIDATES)
_register_erase_hooks()
