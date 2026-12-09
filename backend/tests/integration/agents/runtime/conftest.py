"""Fixtures for the agent runtime's integration tests (S6).

Real Postgres (application tables AND LangGraph's checkpoint tables, in the
`langgraph` schema, created the way the deploy step creates them), real
MinIO, a scripted model. Nothing here calls Azure.

Every test in this directory runs on a SELECTOR event loop: psycopg's async
driver (the checkpointer's) refuses Windows' default proactor loop. The hook
below is pytest-asyncio's per-directory loop-factory seam, so the rest of
the suite keeps its default loop.
"""

import asyncio
import copy
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence

import pytest
from minio import Minio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.agents.domain.responses import AgentResponse
from fdi.modules.agents.domain.runtime import Budget
from fdi.modules.agents.infrastructure.checkpointer import (
    open_checkpointer,
    run_coroutine,
    setup_checkpoints,
)
from fdi.modules.agents.ports import FakeAgentClient
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.agents.runtime.specs import GraphSpec, RuntimeDeps
from fdi.modules.identity.repository import UserRepository
from fdi.modules.research.graphs import AskGraph
from fdi.platform.security import hash_password
from fdi.workers.composition import ALL_PROMPTS

pytestmark = pytest.mark.integration


def pytest_asyncio_loop_factories(
    config: object, item: object
) -> Mapping[str, Callable[[], asyncio.AbstractEventLoop]]:
    if sys.platform == "win32":
        return {"selector": asyncio.SelectorEventLoop}
    return {"default": asyncio.new_event_loop}


@pytest.fixture(scope="session")
def _checkpoints(postgres_url: str, _alembic_applied: None) -> str:
    """The deploy step, run once per session (it is idempotent)."""
    run_coroutine(setup_checkpoints(postgres_url))
    return postgres_url


@pytest.fixture
def session_factory(migrated_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_session_factory(migrated_engine)


@pytest.fixture
async def store(minio_client: Minio) -> ArtifactStore:
    s = ArtifactStore(minio_client, bucket="test-artifacts")
    await s.ensure_bucket()
    return s


async def new_user(session_factory: async_sessionmaker[AsyncSession]) -> str:
    async with session_factory() as s:
        user = await UserRepository(s).create(
            email=f"agent-{uuid.uuid4().hex}@example.test",
            password_hash=hash_password("correct-horse-battery-staple"),
        )
        await s.commit()
        return str(user.id)


@pytest.fixture
async def user_id(session_factory: async_sessionmaker[AsyncSession]) -> str:
    return await new_user(session_factory)


class RecordingAgent(FakeAgentClient):
    """A scripted model that keeps a DEEP copy of every message list it was
    sent -- `answer_question` mutates one list in place, so the base class's
    references would all show the final conversation."""

    def __init__(self, responses: Sequence[AgentResponse]) -> None:
        super().__init__(list(responses))
        self.seen: list[list[dict[str, object]]] = []

    def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
        self.seen.append(copy.deepcopy(messages))
        return super().complete(messages, tools, meta=meta, require_tool=require_tool)


BIG_BUDGET = Budget(max_steps=12, max_dispatches=10, max_tool_calls_per_task=8,
                    max_tokens=300_000, wall_clock_seconds=900)


@pytest.fixture
def make_runtime(session_factory, store, _checkpoints):
    """`make_runtime(agent, graphs=..., ...) -> AgentRunService` over the real
    database and checkpointer."""

    def _make(agent: object | None, *, graphs: Mapping[str, GraphSpec] | None = None,
              embedder=None, vector_store=None, lease_seconds: int = 120,
              extractor=None, extraction_approval_cells: int = 20,
              score_sink=None, registry=None) -> AgentRunService:
        deps = RuntimeDeps(
            session_factory=session_factory, store=store,
            checkpointer=lambda: open_checkpointer(_checkpoints),
            agent_client=agent,  # type: ignore[arg-type]
            prompts=ALL_PROMPTS,
            embedder=embedder, vector_store=vector_store, lease_seconds=lease_seconds,
            graphs=graphs or {"ask": AskGraph()}, extractor=extractor,
            extraction_approval_cells=extraction_approval_cells, score_sink=score_sink,
            registry=registry,
        )
        return AgentRunService(deps)

    return _make


async def submit_run(
    session_factory: async_sessionmaker[AsyncSession], user_id: str, question: str, *,
    spec: GraphSpec | None = None, params: Mapping[str, object] | None = None,
    budget: Budget = BIG_BUDGET, api_job_id: str | None = None, company_id: str | None = None,
) -> str:
    async with session_factory() as s:
        submitted = await AgentRunService.submit(
            s, spec or AskGraph(), user_id=user_id, request=question, params=params or {},
            base_budget=budget, correlation_id=str(uuid.uuid4()), api_job_id=api_job_id,
            company_id=company_id,
        )
        await s.commit()
    return submitted.run_id


async def dispatch_version(session_factory, run_id: str) -> int:
    async with session_factory() as s:
        run = await AgentRunRepository(s).get(run_id)
        assert run is not None
        return run.dispatch_version


async def run_row(session_factory, run_id: str):
    async with session_factory() as s:
        return await AgentRunRepository(s).get(run_id)


async def event_types(session_factory, run_id: str) -> list[str]:
    async with session_factory() as s:
        rows = await AgentRunRepository(s).events(run_id)
    seqs = [r.seq for r in rows]
    assert seqs == list(range(1, len(seqs) + 1)), f"event sequence has a gap: {seqs}"
    return [r.type for r in rows]


async def make_stale(session_factory, run_id: str) -> None:
    """What a lost worker leaves behind: a lease nobody renews."""
    async with session_factory() as s:
        await s.execute(text(
            "UPDATE agent_run SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"
        ), {"id": run_id})
        await s.commit()
