"""execute_tool against real Postgres/MinIO with Fake embedder/vector_store --
no live Azure/Milvus. Reuses test_hybrid_search.py's fixture pattern."""

import uuid

import pytest
from minio import Minio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.agents.tools.retrieval import AgentContext, execute_tool
from fdi.modules.documents import BasisStage, DagResolver, intake_document
from fdi.modules.documents.domain.semantic import SectionType
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.ports.ocr import FakeOcrClient
from fdi.modules.documents.ports.semantic import FakeSemanticClient
from fdi.modules.documents.stages.ast import AstStage
from fdi.modules.documents.stages.graph import GraphStage
from fdi.modules.documents.stages.normalize import NormalizeStage
from fdi.modules.documents.stages.ocr import OcrStage
from fdi.modules.documents.stages.provenance import ProvenanceStage
from fdi.modules.documents.stages.semantic import SemanticStage
from fdi.modules.documents.stages.structure import StructureStage
from fdi.modules.retrieval.ports.embeddings import FakeEmbeddingClient
from fdi.modules.retrieval.ports.vector import FakeVectorStore
from fdi.modules.retrieval.stages.chunks import ChunksStage
from fdi.modules.retrieval.stages.embedding import EmbeddingStage
from fdi.modules.retrieval.stages.index import IndexStage
from tests.support.run_stage import run_stage

pytestmark = pytest.mark.integration


@pytest.fixture
def session_factory(migrated_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_session_factory(migrated_engine)


@pytest.fixture
async def store(minio_client: Minio) -> ArtifactStore:
    s = ArtifactStore(minio_client, bucket="test-artifacts")
    await s.ensure_bucket()
    return s


# --------------------------------------------------------------------------
# Error-path tests -- only need execute_tool + AgentContext.
# --------------------------------------------------------------------------


async def test_unknown_tool_returns_structured_error(session_factory, store) -> None:
    async with session_factory() as s:
        ctx = AgentContext(session=s, store=store, embedder=None, vector_store=None)
        out = await execute_tool("not_a_real_tool", {}, ctx=ctx)
    assert out == {"error": "unknown tool 'not_a_real_tool'"}


async def test_bad_arguments_returns_structured_error(session_factory, store) -> None:
    async with session_factory() as s:
        ctx = AgentContext(session=s, store=store, embedder=None, vector_store=None)
        out = await execute_tool("search", {}, ctx=ctx)  # missing required "query"
    assert "error" in out and "search" in out["error"]


# --------------------------------------------------------------------------
# Happy path.
# --------------------------------------------------------------------------


async def test_search_happy_path(session_factory, store) -> None:
    marker = uuid.uuid4().hex
    reg = StageRegistry()
    for stage in (OcrStage(), NormalizeStage(), AstStage(), SemanticStage(), GraphStage(),
                  ProvenanceStage(), StructureStage(), BasisStage(), ChunksStage(),
                  EmbeddingStage(), IndexStage()):
        reg.register(stage)
    resolver = DagResolver(reg.all())
    embedder = FakeEmbeddingClient(dim=8)
    vector_store = FakeVectorStore()

    fake_ocr = FakeOcrClient({
        "content": "ACME",
        "pages": [{"pageNumber": 1, "lines": [], "words": []}],
        "paragraphs": [
            {"role": "sectionHeading", "content": "Balance Sheet"},
            {"content": f"Total Assets 100 {marker}"},
        ],
        "tables": [],
    })
    doc = await intake_document(
        pdf=f"%PDF-1.7\n%fake-{uuid.uuid4()}\n".encode(), filename="bs.pdf",
        doc_key=f"acme-{marker}", content_type="application/pdf",
        session_factory=session_factory, store=store,
    )
    common = {"doc_id": doc.id, "correlation_id": "c1", "session_factory": session_factory,
              "store": store, "registry": reg, "resolver": resolver}
    await run_stage(
        stage_name="ocr", run_id=str(uuid.uuid4()), services={"ocr": fake_ocr}, **common
    )
    await run_stage(stage_name="normalize", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="ast", run_id=str(uuid.uuid4()), services={}, **common)
    sem_map = {"Balance Sheet": SectionType.BALANCE_SHEET.value}
    await run_stage(
        stage_name="semantic", run_id=str(uuid.uuid4()),
        services={"semantic": FakeSemanticClient(sem_map)},
        **common,
    )
    await run_stage(stage_name="structure", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="graph", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="provenance", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="basis", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="chunks", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(
        stage_name="embedding", run_id=str(uuid.uuid4()),
        services={"embedder": embedder}, **common,
    )
    await run_stage(
        stage_name="index", run_id=str(uuid.uuid4()),
        services={"vector_store": vector_store}, **common,
    )

    async with session_factory() as s:
        ctx = AgentContext(session=s, store=store, embedder=embedder, vector_store=vector_store)
        out = await execute_tool(
            "search", {"query": f"Total Assets 100 {marker}"}, ctx=ctx
        )
    assert "results" in out
    assert out["results"]
    assert out["results"][0]["doc_id"] == doc.id
