"""Shared fixtures for the S3 extraction tests: indexed Reports through the
real stage chain (fake OCR / semantic / embedding / vector store -- no Azure
anywhere), and a fake model that answers whichever Fields a prompt asks for
and records them, so a test can assert WHICH Fields reached the model."""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable, Mapping, Sequence

from fdi.modules.documents import BasisStage, DagResolver, intake_document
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
from fdi.modules.extraction.domain.extractor import ExtractResult, FieldSpec
from fdi.modules.extraction.models import FieldRead
from fdi.modules.extraction.services.extractor.orchestrator import EngineField, extract_fields
from fdi.modules.extraction.services.extractor.prompting import ExtractContext, ExtractorClient
from fdi.modules.retrieval.ports.embeddings import FakeEmbeddingClient
from fdi.modules.retrieval.ports.vector import FakeVectorStore
from fdi.modules.retrieval.stages.chunks import ChunksStage
from fdi.modules.retrieval.stages.embedding import EmbeddingStage
from fdi.modules.retrieval.stages.index import IndexStage
from tests.support.run_stage import run_stage

_FIELD_PATH = re.compile(r'field_path="([^"]+)"')

CHAIN = ("ocr", "normalize", "ast", "semantic", "structure", "graph", "provenance",
         "basis", "chunks", "embedding", "index")


class AnsweringClient:
    """Answers every field_path in a batched prompt: `values[path]` when
    given, else 1.0, quoting that value unless `snippets[path]` says otherwise.
    `fail(paths)` -> True makes that call raise (a model
    outage). `calls` records the Field paths each call asked for."""

    model_id = "fake-answering"

    def __init__(
        self,
        values: Mapping[str, object] | None = None,
        *,
        fail: Callable[[list[str]], bool] | None = None,
        confidence: float = 0.9,
        snippets: Mapping[str, str] | None = None,
    ) -> None:
        self.values = dict(values or {})
        self.snippets = dict(snippets or {})
        self.fail = fail
        self.confidence = confidence
        self.calls: list[list[str]] = []

    @property
    def fields_asked(self) -> list[str]:
        return [p for call in self.calls for p in call]

    def extract(self, *, system: str, user: str, meta: object = None) -> ExtractResult:
        paths = _FIELD_PATH.findall(user)
        self.calls.append(paths)
        if self.fail is not None and self.fail(paths):
            raise RuntimeError("model unavailable")
        return ExtractResult(data={
            p: {"value": (value := self.values.get(p, 1.0)), "confidence": self.confidence,
                "source": {"page": 1, "snippet": self.snippets.get(p, f"Total revenue {value}"),
                           "evidence_ids": []}}
            for p in paths
        })


def engine_field(spec: FieldSpec) -> EngineField:
    """`spec` as the engine takes it: an identity from its path, and a
    definition hash that moves with any part of it."""
    identity = spec.field_path or f"{spec.unit_id}/{spec.field_name}"
    return EngineField(
        field_id=str(uuid.uuid5(uuid.NAMESPACE_URL, identity)),
        definition_hash=hashlib.sha256(repr(spec).encode()).hexdigest(), spec=spec,
    )


async def read_fields(
    ctx: ExtractContext, specs: Sequence[FieldSpec], client: ExtractorClient, *,
    force: bool = False,
) -> list[FieldRead]:
    """`extract_fields` over plain specs: the read each now points at, in input order."""
    fields = [engine_field(f) for f in specs]
    results = await extract_fields(ctx=ctx, fields=fields, client=client,
                                   forced=[f.field_id for f in fields] if force else ())
    return [r.read for r in results]


async def indexed_report(
    session_factory, store, *, embedder: FakeEmbeddingClient,
    vector_store: FakeVectorStore, doc_key: str | None = None,
) -> str:
    """One Report through the whole chain up to `index`: a statement-like
    table and a narrative paragraph, embedded into the shared fakes."""
    marker = uuid.uuid4().hex
    reg = StageRegistry()
    for stage in (OcrStage(), NormalizeStage(), AstStage(), SemanticStage(), GraphStage(),
                  ProvenanceStage(), ChunksStage(), StructureStage(), BasisStage(),
                  EmbeddingStage(), IndexStage()):
        reg.register(stage)
    resolver = DagResolver(reg.all())
    ocr = FakeOcrClient({
        "content": "ACME LTD",
        "pages": [{"pageNumber": 1, "lines": [], "words": []}],
        "paragraphs": [
            {"role": "sectionHeading", "content": "Statement of Profit and Loss",
             "boundingRegions": [{"pageNumber": 1, "polygon": [0, 0, 1, 0, 1, 1, 0, 1]}]},
            {"content": f"ACME Ltd reports its results {marker}.",
             "boundingRegions": [{"pageNumber": 1, "polygon": [0, 2, 1, 2, 1, 3, 0, 3]}]},
        ],
        "tables": [{
            "rowCount": 3, "columnCount": 2, "spans": [{"offset": 0, "length": 40}],
            "boundingRegions": [{"pageNumber": 1, "polygon": []}],
            "cells": [
                {"rowIndex": 0, "columnIndex": 0, "kind": "columnHeader",
                 "content": "Particulars"},
                {"rowIndex": 0, "columnIndex": 1, "kind": "columnHeader", "content": "FY25"},
                {"rowIndex": 1, "columnIndex": 0, "content": "Revenue from operations"},
                {"rowIndex": 1, "columnIndex": 1, "content": "1,000"},
                {"rowIndex": 2, "columnIndex": 0, "content": "Total expenses"},
                {"rowIndex": 2, "columnIndex": 1, "content": "800"},
            ],
        }],
    })
    doc = await intake_document(
        pdf=f"%PDF-1.7\n%fake-{uuid.uuid4()}\n".encode(), filename="r.pdf",
        doc_key=doc_key or f"acme-{marker}", content_type="application/pdf",
        session_factory=session_factory, store=store,
    )
    services = {
        "ocr": {"ocr": ocr},
        "semantic": {"semantic": FakeSemanticClient({"Statement of Profit and Loss": "MDNA"})},
        "embedding": {"embedder": embedder},
        "index": {"vector_store": vector_store},
    }
    for name in CHAIN:
        await run_stage(
            doc_id=doc.id, stage_name=name, run_id=str(uuid.uuid4()), correlation_id="c1",
            session_factory=session_factory, store=store, registry=reg, resolver=resolver,
            services=services.get(name, {}),
        )
    return doc.id


class PolicyExtractor:
    """An extractor behind the REAL model-call policy (LLM observability O4):
    `inner` answers, and each call is a `model.call` span described as the
    Azure client describes a chat completion -- so a run traced with it has
    real `extract.field` generations."""

    model_id = "fake-policy"
    SERVED_MODEL = "gpt-4.1-2025-04-14"

    def __init__(self, inner: AnsweringClient) -> None:
        from fdi.infrastructure.llm.model_policy import ModelCallPolicy

        self.inner = inner
        self.policy = ModelCallPolicy(sleep=lambda _s: None)

    def extract(self, *, system: str, user: str, meta: object = None) -> ExtractResult:
        import dataclasses
        import json

        from fdi.infrastructure.llm.model_policy import ChatReply, ChatRequest
        from fdi.shared.llm.call import CallMeta

        assert isinstance(meta, CallMeta)

        def reply(r: ExtractResult) -> ChatReply:
            return ChatReply(input_tokens=100, output_tokens=20,
                             response_model=self.SERVED_MODEL, finish_reason="stop",
                             content=json.dumps(r.data))

        result, _ = self.policy.call(
            lambda: self.inner.extract(system=system, user=user, meta=meta),
            meta=dataclasses.replace(meta, json_reply=True), model="gpt-4.1",
            source="extractor",
            request=ChatRequest(messages=[{"role": "system", "content": system},
                                          {"role": "user", "content": user}]),
            reply=reply)
        return result
