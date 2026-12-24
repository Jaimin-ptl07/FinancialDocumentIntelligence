"""What bounds one agent tool call: its timeout, and work that would block the
worker's event loop. Measured 2026-12-24: with Milvus paused, a search hung
and froze the whole loop -- lease heartbeat included -- for 81 s."""

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import cast

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.agents.domain.runtime import WriteClass
from fdi.modules.agents.tools.registry import (
    RESEARCH,
    TOOL_TIMEOUT_SECONDS,
    RegisteredTool,
    ToolEnv,
    ToolRegistry,
    ToolResult,
)
from fdi.modules.research.tools.specialists import agent_registry
from fdi.modules.retrieval.ports.embeddings import FakeEmbeddingClient
from fdi.modules.retrieval.ports.vector import FakeVectorStore
from fdi.modules.retrieval.services import search


class _Session:
    def __init__(self) -> None:
        self.rollbacks = 0

    async def rollback(self) -> None:
        self.rollbacks += 1


class _NoArgs(BaseModel):
    pass


def _env() -> ToolEnv:
    return ToolEnv(session=_Session(), store=object())  # type: ignore[arg-type]


def _registry(run, *, write_class: WriteClass = WriteClass.READ_ONLY,  # type: ignore[no-untyped-def]
              timeout_s: float | None = 5.0) -> ToolRegistry:
    reg = ToolRegistry(allow_writes=True)
    reg.register(RegisteredTool(name="probe", description="t", args=_NoArgs,
                                write_class=write_class, allowed=frozenset({RESEARCH}),
                                run=run, timeout_s=timeout_s))
    return reg


async def test_a_tool_that_hangs_is_a_timeout_result_and_its_session_is_rolled_back() -> None:
    async def hang(args: BaseModel, env: ToolEnv) -> ToolResult:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    env = _env()
    started = time.monotonic()
    out = await _registry(hang, timeout_s=0.05).call(RESEARCH, "probe", {}, env)
    assert time.monotonic() - started < 2
    assert out.error == "tool 'probe' timed out after 0.05 s"
    assert cast(_Session, env.session).rollbacks == 1


async def test_a_tool_s_own_timeout_error_is_not_reported_as_the_tool_limit() -> None:
    async def inner(args: BaseModel, env: ToolEnv) -> ToolResult:
        raise TimeoutError("inner")

    out = await _registry(inner).call(RESEARCH, "probe", {}, _env())
    assert out.error == "tool 'probe' failed: TimeoutError: inner"


async def test_cancelling_the_run_is_not_swallowed_as_a_tool_timeout() -> None:
    async def hang(args: BaseModel, env: ToolEnv) -> ToolResult:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    call = asyncio.create_task(_registry(hang).call(RESEARCH, "probe", {}, _env()))
    await asyncio.sleep(0.01)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call


def test_every_tool_but_run_extraction_is_bounded() -> None:
    """run_extraction makes one bounded model call per cell and an Invitee can
    approve any number of cells, so no fixed limit fits it."""
    limits = {n: t.timeout_s for n, t in agent_registry().tools.items()}
    assert limits.pop("run_extraction") is None
    assert set(limits.values()) == {TOOL_TIMEOUT_SECONDS}


class _ThreadSpy(FakeVectorStore):
    def __init__(self) -> None:
        super().__init__()
        self.threads: set[int] = set()

    def search(self, vector, k, *, filter=""):  # type: ignore[no-untyped-def]
        self.threads.add(threading.get_ident())
        return []

    def search_text(self, query, k, *, filter=""):  # type: ignore[no-untyped-def]
        self.threads.add(threading.get_ident())
        return []


class _EmbedSpy(FakeEmbeddingClient):
    threads: set[int]

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.threads = {threading.get_ident()}
        return super().embed(texts)


async def test_vector_searches_and_the_query_embedding_run_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_docs(session: object, ids: object) -> dict[str, object]:
        return {}

    monkeypatch.setattr(search, "_docs_for", no_docs)
    session = cast(AsyncSession, SimpleNamespace())
    store, embedder = _ThreadSpy(), _EmbedSpy(dim=8)
    await search.vector_search(session=session, embedder=embedder, vector_store=store,
                               query="revenue", k=3)
    await search.bm25_search(session=session, vector_store=store, query="revenue", k=3)
    loop_thread = threading.get_ident()
    assert store.threads and loop_thread not in store.threads
    assert loop_thread not in embedder.threads


@pytest.mark.parametrize("tool", ["search_document_sections", "search_financial_tables"])
async def test_a_search_whose_store_failed_says_so_instead_of_finding_nothing(
    tool: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fdi.modules.retrieval.services.evidence import EvidencePackage, PathOutcome
    from fdi.modules.retrieval.services.unified import RetrievalService

    status = "degraded"

    async def retrieve(self: RetrievalService, request: object) -> EvidencePackage:
        return EvidencePackage(evidence=(), reports=(), paths=(
            PathOutcome("hybrid", status, "milvus down" if status == "degraded" else None),))

    monkeypatch.setattr(RetrievalService, "retrieve", retrieve)
    args = {"query": "revenue", "doc_id": "d1"}
    out = await agent_registry().call(RESEARCH, tool, args, _env())
    assert out.result["paths"] == [
        {"path": "hybrid", "status": "degraded", "reason": "milvus down"}]
    status = "ok"
    out = await agent_registry().call(RESEARCH, tool, args, _env())
    assert "paths" not in out.result  # nothing to report: the result is unchanged
