"""AstStage auto-chains off NormalizeStage AND OcrStage: `ast` is a DERIVED
stage (`deps=("normalize", "ocr")`) that builds the naive title/sections/
paragraphs AST from the unified document, then additively attaches
`table_refs`/`figure_refs` (Phase 3b) from the `ocr` artifact's `sections[]`
hierarchy, against real Postgres + MinIO with a FAKE OCR client."""

import uuid

import pytest
from minio import Minio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.keys import artifact_key, derived_input_hash
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import run_stage
from fdi.modules.documents.ports.ocr import FakeOcrClient
from fdi.modules.documents.services.intake import intake_document
from fdi.modules.documents.stages.ast import AstStage
from fdi.modules.documents.stages.normalize import NormalizeStage
from fdi.modules.documents.stages.ocr import OcrStage
from fdi.platform.db.repository import RegistryRepository

pytestmark = pytest.mark.integration


@pytest.fixture
def session_factory(migrated_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_session_factory(migrated_engine)


@pytest.fixture
async def store(minio_client: Minio) -> ArtifactStore:
    s = ArtifactStore(minio_client, bucket="test-artifacts")
    await s.ensure_bucket()
    return s


async def test_ast_chains_off_normalize(session_factory, store) -> None:  # fixtures from conftest
    doc = await intake_document(
        pdf=f"%PDF-1.7\n%fake-pdf-body-{uuid.uuid4()}\n".encode(),
        filename="a.pdf",
        doc_key=str(uuid.uuid4()),
        content_type="application/pdf",
        session_factory=session_factory,
        store=store,
    )

    fake = FakeOcrClient(
        {
            "content": "ACME",
            "pages": [{"pageNumber": 1, "lines": [], "words": []}],
            "paragraphs": [
                {"role": "title", "content": "ACME LTD"},
                {"role": "sectionHeading", "content": "Directors' Report"},
                {"content": "The board is pleased."},
            ],
            "tables": [
                {
                    "rowCount": 1, "columnCount": 1, "boundingRegions": [], "cells": [],
                    "spans": [], "caption": {"content": "T0", "boundingRegions": []},
                    "footnotes": [],
                },
            ],
            "figures": [
                {"caption": {"content": "Org chart"}, "boundingRegions": []},
            ],
            "sections": [
                {"elements": ["/paragraphs/0", "/paragraphs/1", "/tables/0",
                              "/paragraphs/2", "/figures/0"]},
            ],
        }
    )

    reg = StageRegistry()
    reg.register(OcrStage())
    reg.register(NormalizeStage())
    reg.register(AstStage())
    resolver = DagResolver(reg.all())

    assert "ast" in resolver.successors("normalize")  # the chain is automatic
    assert "ast" in resolver.successors("ocr")  # ... off BOTH deps

    common = {
        "doc_id": doc.id,
        "correlation_id": "c1",
        "session_factory": session_factory,
        "store": store,
        "registry": reg,
        "resolver": resolver,
    }
    await run_stage(stage_name="ocr", run_id=str(uuid.uuid4()), services={"ocr": fake}, **common)
    await run_stage(stage_name="normalize", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="ast", run_id=str(uuid.uuid4()), services={}, **common)

    async with session_factory() as s:
        facts = await RegistryRepository(s).runs_for_document(doc.id)

    ast_key = artifact_key(
        doc.id, "ast", 4,
        derived_input_hash([facts["normalize"].output_hash, facts["ocr"].output_hash]),
    )
    body = await store.get_json(ast_key)
    assert body["schema_version"] == 2
    assert body["title"] == "ACME LTD"
    assert body["title_source_index"] == 0
    assert body["sections"] == [
        {
            "heading": "Directors' Report",
            "heading_source_index": 1,
            "paragraphs": ["The board is pleased."],
            "paragraph_source_indices": [2],
            "table_refs": [0],
            "figure_refs": [{"index": 0, "caption": "Org chart"}],
        }
    ]
