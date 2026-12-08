"""IndexStage v3 auto-chains off BOTH EmbeddingStage and ChunksStage: the
upserted Milvus metadata carries `section_type` + `page` sourced from the RT-1
`chunks` artifact (SP-14's `heading` + `chunk_id`), plus RT-9's `text` (the
chunk body -- the BM25 input Milvus scores server-side) and `doc_id` (a
filterable scalar). Against real Postgres + MinIO with FAKE OCR + semantic +
embedding clients and a FakeVectorStore that records every upserted item.

A focused, non-containerised unit test below drives `IndexStage.run` directly
against a hand-built `StageContext` to exercise the no-matching-`chunks`-record
fallback, which the containerised test above cannot reach (its chunks always
have a matching record)."""

import uuid

import pytest
from minio import Minio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.semantic import SectionType
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import run_stage
from fdi.modules.documents.pipeline.stage import StageContext
from fdi.modules.documents.ports.ocr import FakeOcrClient
from fdi.modules.documents.ports.semantic import FakeSemanticClient
from fdi.modules.documents.services.intake import intake_document
from fdi.modules.documents.stages.ast import AstStage
from fdi.modules.documents.stages.basis import BasisStage
from fdi.modules.documents.stages.graph import GraphStage
from fdi.modules.documents.stages.normalize import NormalizeStage
from fdi.modules.documents.stages.ocr import OcrStage
from fdi.modules.documents.stages.provenance import ProvenanceStage
from fdi.modules.documents.stages.semantic import SemanticStage
from fdi.modules.documents.stages.structure import StructureStage
from fdi.pipeline.embeddings import FakeEmbeddingClient
from fdi.pipeline.stages.chunks import ChunksStage
from fdi.pipeline.stages.embedding import EmbeddingStage
from fdi.pipeline.stages.index import IndexStage
from fdi.pipeline.vectorstore import FakeVectorStore

pytestmark = pytest.mark.integration


@pytest.fixture
def session_factory(migrated_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_session_factory(migrated_engine)


@pytest.fixture
async def store(minio_client: Minio) -> ArtifactStore:
    s = ArtifactStore(minio_client, bucket="test-artifacts")
    await s.ensure_bucket()
    return s


def _registry() -> StageRegistry:
    reg = StageRegistry()
    reg.register(OcrStage())
    reg.register(NormalizeStage())
    reg.register(AstStage())
    reg.register(SemanticStage())
    reg.register(GraphStage())
    reg.register(ProvenanceStage())
    reg.register(StructureStage())
    reg.register(BasisStage())
    reg.register(ChunksStage())
    reg.register(EmbeddingStage())
    reg.register(IndexStage())
    return reg


async def test_index_upserts_enriched_metadata(session_factory, store) -> None:
    doc = await intake_document(
        pdf=f"%PDF-1.7\n%fake-pdf-body-{uuid.uuid4()}\n".encode(),
        filename="a.pdf",
        doc_key=str(uuid.uuid4()),
        content_type="application/pdf",
        session_factory=session_factory,
        store=store,
    )
    fake_ocr = FakeOcrClient(
        {
            "content": "ACME",
            "pages": [{"pageNumber": 1, "lines": [], "words": []}],
            "paragraphs": [
                {
                    "role": "title",
                    "content": "ACME LTD",
                    "boundingRegions": [{"pageNumber": 1, "polygon": [0, 0, 1, 0, 1, 1, 0, 1]}],
                },
                {
                    "role": "sectionHeading",
                    "content": "Balance Sheet",
                    "boundingRegions": [{"pageNumber": 1, "polygon": [0, 1, 1, 1, 1, 2, 0, 2]}],
                },
                {
                    "content": "Assets 100",
                    "boundingRegions": [{"pageNumber": 1, "polygon": [0, 2, 1, 2, 1, 3, 0, 3]}],
                },
            ],
            "tables": [],
        }
    )
    fake_semantic = FakeSemanticClient({"Balance Sheet": SectionType.BALANCE_SHEET.value})
    fake_embedder = FakeEmbeddingClient(dim=8)
    fake_store = FakeVectorStore()

    reg = _registry()
    resolver = DagResolver(reg.all())

    assert "index" in resolver.successors("embedding")
    assert "index" in resolver.successors("chunks")

    common = {
        "doc_id": doc.id,
        "correlation_id": "c1",
        "session_factory": session_factory,
        "store": store,
        "registry": reg,
        "resolver": resolver,
    }
    await run_stage(
        stage_name="ocr", run_id=str(uuid.uuid4()), services={"ocr": fake_ocr}, **common
    )
    await run_stage(stage_name="normalize", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="ast", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(
        stage_name="semantic",
        run_id=str(uuid.uuid4()),
        services={"semantic": fake_semantic},
        **common,
    )
    await run_stage(stage_name="structure", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="graph", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="provenance", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="basis", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="chunks", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(
        stage_name="embedding",
        run_id=str(uuid.uuid4()),
        services={"embedder": fake_embedder},
        **common,
    )
    await run_stage(
        stage_name="index",
        run_id=str(uuid.uuid4()),
        services={"vector_store": fake_store},
        **common,
    )

    query_vector = fake_embedder.embed(["Balance Sheet\nAssets 100"])[0]
    hits = fake_store.search(query_vector, k=1)
    assert hits[0]["id"] == f"{doc.id}:s0"
    assert hits[0]["metadata"] == {
        "text": "Balance Sheet\nAssets 100",
        "doc_id": doc.id,
        "heading": "Balance Sheet",
        "chunk_id": "s0",
        "section_type": "BALANCE_SHEET",
        "page": 1,
        # S4 vector schema v3: page 1 lies in no basis region of this fixture.
        "basis": "unknown",
        "kind": "passage",
    }


async def test_index_upserts_chunk_missing_from_chunks_artifact() -> None:
    """An embedding chunk whose `chunk_id` has no matching record in the
    `chunks` artifact must still be upserted -- with `text == ""`, not `None`
    and not dropped. `text` is a Milvus `str` field: a `None` there would fail
    at upsert, and dropping the chunk would be a silent retrieval hole (it
    would never surface via BM25 OR vector search). No Docker needed: this
    drives `IndexStage.run` directly against a hand-built `StageContext`, so
    the `chunks` artifact can omit the chunk's record entirely."""
    fake_store = FakeVectorStore()
    orphan_vector = [1.0, 0.0]

    async def read_artifact(doc_id: str, stage_name: str) -> object:
        if stage_name == "embedding":
            return {
                "schema_version": 1,
                "model": "fake",
                "dim": 2,
                "chunks": [{"chunk_id": "orphan", "heading": None, "vector": orphan_vector}],
            }
        if stage_name == "chunks":
            # deliberately has NO record for chunk_id "orphan"
            return {"schema_version": 1, "chunks": []}
        if stage_name == "basis":
            return {"schema_version": 1, "regions": [], "default_basis": "unknown"}
        raise AssertionError(f"unexpected read_artifact stage: {stage_name!r}")

    ctx = StageContext(
        doc_id="doc-orphan",
        read_artifact=read_artifact,
        services={"vector_store": fake_store},
    )

    result = await IndexStage().run(ctx)

    assert result == {"schema_version": 1, "upserted": 1}
    hits = fake_store.search(orphan_vector, k=1)
    assert hits[0]["id"] == "doc-orphan:orphan"
    assert hits[0]["metadata"]["text"] == ""  # explicit empty string, not falsy-check
    assert hits[0]["metadata"]["section_type"] is None
    assert hits[0]["metadata"]["page"] is None


def test_index_stage_version_is_4() -> None:
    """v3 rows carry `text` and `doc_id`; v2 rows carry neither. The bump is
    what re-runs `index` -- and only `index` -- for already-ingested
    documents, since the DAG is content-addressed on {stage}/v{version}."""
    assert IndexStage().version == 4
    assert IndexStage.deps == ("embedding", "chunks", "basis")


async def test_index_is_successor_of_embedding_and_chunks() -> None:
    import fdi.pipeline.stages  # noqa: F401 - registers built-ins
    from fdi.modules.documents.pipeline.registry import REGISTRY
    from fdi.modules.documents.pipeline.resolver import DagResolver as _DagResolver

    resolver = _DagResolver(REGISTRY.all())
    assert "index" in resolver.successors("embedding")
    assert "index" in resolver.successors("chunks")
