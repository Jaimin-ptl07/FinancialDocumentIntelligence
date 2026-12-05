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
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from minio import Minio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.pipeline.agent import AgentClient
from fdi.pipeline.embeddings import EmbeddingClient
from fdi.pipeline.extractor import ExtractorClient
from fdi.pipeline.graphstore import GraphStore
from fdi.pipeline.vectorstore import VectorStore
from fdi.platform.agent import AzureOpenAIAgentClient
from fdi.platform.config import Settings, get_settings
from fdi.platform.db.engine import make_engine, make_session_factory
from fdi.platform.embeddings import BgeEmbeddingClient
from fdi.platform.extractor import AzureOpenAIExtractorClient
from fdi.platform.graphstore import PostgresGraphStore
from fdi.platform.ocr import AzureOcrClient
from fdi.platform.semantic import AzureOpenAIClient
from fdi.platform.storage.artifact_store import ArtifactStore
from fdi.platform.vectorstore import MilvusVectorStore


def make_minio(settings: Settings) -> Minio:
    return Minio(
        settings.s3_endpoint,
        access_key=settings.s3_access_key,
        secret_key=settings.s3_secret_key,
        secure=settings.s3_secure,
    )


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
                              bucket=store_bucket or settings.s3_bucket)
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
