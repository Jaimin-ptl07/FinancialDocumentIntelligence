"""SemanticStage auto-chains off AstStage: `semantic` is a DERIVED stage
(`deps=("ast",)`) that classifies each AST section via an injected
SemanticClient, against real Postgres + MinIO with FAKE OCR + semantic
clients. Proves the cache hit does NOT call the (fake) LLM twice."""

import uuid
from collections.abc import Mapping

import pytest
from minio import Minio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.keys import artifact_key, derived_input_hash
from fdi.modules.documents.domain.semantic import ClassifyResult, SectionType
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import run_stage
from fdi.modules.documents.ports.ocr import FakeOcrClient
from fdi.modules.documents.ports.semantic import FakeSemanticClient
from fdi.modules.documents.services.intake import intake_document
from fdi.modules.documents.stages.ast import AstStage
from fdi.modules.documents.stages.normalize import NormalizeStage
from fdi.modules.documents.stages.ocr import OcrStage
from fdi.modules.documents.stages.semantic import SemanticClassificationError, SemanticStage
from fdi.modules.usage import UsagePrices
from fdi.platform.db.repository import RegistryRepository
from fdi.shared.llm.pricing import LlmCallUsage

pytestmark = pytest.mark.integration

# The settings prices a ledger row without `cost_usd` is priced at.
PRICES = UsagePrices(2.5, 10.0)


@pytest.fixture
def session_factory(migrated_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_session_factory(migrated_engine)


@pytest.fixture
async def store(minio_client: Minio) -> ArtifactStore:
    s = ArtifactStore(minio_client, bucket="test-artifacts")
    await s.ensure_bucket()
    return s


async def test_semantic_stage_runs_and_caches(  # fixtures from conftest
    session_factory, store
) -> None:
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
                {"role": "title", "content": "ACME LTD"},
                {"role": "sectionHeading", "content": "Balance Sheet"},
                {"content": "Assets 100"},
            ],
            "tables": [],
        }
    )
    fake_semantic = FakeSemanticClient({"Balance Sheet": SectionType.BALANCE_SHEET.value})

    reg = StageRegistry()
    reg.register(OcrStage())
    reg.register(NormalizeStage())
    reg.register(AstStage())
    reg.register(SemanticStage())
    resolver = DagResolver(reg.all())

    assert "semantic" in resolver.successors("ast")  # the chain is automatic

    common = {
        "doc_id": doc.id,
        "correlation_id": "c1",
        "session_factory": session_factory,
        "store": store,
        "registry": reg,
        "resolver": resolver,
    }
    ocr_services = {"ocr": fake_ocr}
    semantic_services = {"semantic": fake_semantic}
    await run_stage(stage_name="ocr", run_id=str(uuid.uuid4()), services=ocr_services, **common)
    await run_stage(stage_name="normalize", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="ast", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(
        stage_name="semantic", run_id=str(uuid.uuid4()), services=semantic_services, **common
    )
    # Second run: content-addressed cache hit -- must NOT call the fake LLM twice.
    await run_stage(
        stage_name="semantic", run_id=str(uuid.uuid4()), services=semantic_services, **common
    )
    assert fake_semantic.calls == 1

    async with session_factory() as s:
        facts = await RegistryRepository(s).runs_for_document(doc.id)

    semantic_key = artifact_key(
        doc.id, "semantic", SemanticStage.version, derived_input_hash([facts["ast"].output_hash])
    )
    body = await store.get_json(semantic_key)
    assert body["sections"] == [
        {"heading": "Balance Sheet", "type": "BALANCE_SHEET", "paragraph_count": 1}
    ]


class _UsageCarryingSemanticClient:
    """A classify() double that -- unlike FakeSemanticClient, which always
    returns `usage=None` (see FakeSemanticClient's own docstring: "usage is
    None from every fake/test double") -- returns a real LlmCallUsage on
    every call, to prove SemanticStage.run actually records it."""

    def __init__(self, labels: Mapping[str, str]) -> None:
        self._labels = labels
        self.calls = 0

    def classify(self, heading: str, text: str, *, meta: object = None,
                 system: str = "") -> ClassifyResult:
        self.calls += 1
        return ClassifyResult(
            label=self._labels.get(heading, SectionType.OTHER.value),
            usage=LlmCallUsage(
                model="gpt-4o", input_tokens=10, output_tokens=5, duration_ms=50
            ),
        )


async def test_semantic_stage_records_one_llm_usage_event_per_section(
    session_factory, store
) -> None:
    doc = await intake_document(
        pdf=f"%PDF-1.7\n%fake-pdf-body-{uuid.uuid4()}\n".encode(),
        filename="c.pdf",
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
                {"role": "title", "content": "ACME LTD"},
                {"role": "sectionHeading", "content": "Balance Sheet"},
                {"content": "Assets 100"},
                {"role": "sectionHeading", "content": "Income Statement"},
                {"content": "Revenue 50"},
            ],
            "tables": [],
        }
    )
    usage_semantic = _UsageCarryingSemanticClient({
        "Balance Sheet": SectionType.BALANCE_SHEET.value,
        "Income Statement": SectionType.INCOME_STATEMENT.value,
    })

    reg = StageRegistry()
    reg.register(OcrStage())
    reg.register(NormalizeStage())
    reg.register(AstStage())
    reg.register(SemanticStage())
    resolver = DagResolver(reg.all())

    common = {
        "doc_id": doc.id, "correlation_id": "c1", "session_factory": session_factory,
        "store": store, "registry": reg, "resolver": resolver,
    }
    await run_stage(stage_name="ocr", run_id=str(uuid.uuid4()),
                     services={"ocr": fake_ocr}, **common)
    await run_stage(stage_name="normalize", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="ast", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()),
                     services={"semantic": usage_semantic}, **common)

    async with session_factory() as s:
        rows = await RegistryRepository(s).document_cost_by_source(doc.id, prices=PRICES)
    semantic_row = next(r for r in rows if r["source"] == "semantic_classify")
    assert semantic_row["call_count"] == 2  # two sections classified


class _FlakySemanticClient:
    """Raises for any heading in `failing_headings`; classifies every other
    section normally (with real usage). Proves per-section resilience
    (SemanticStage.run guards each classify() call individually, added
    after a real Azure OpenAI content-filter rejection on one section of a
    1000+-section production filing took down the whole stage): a rejected
    section degrades to OTHER and bills nothing for that one call, while
    every other section -- including ones AFTER the failure -- still
    classifies, bills normally, and the stage itself ends up done, not
    failed."""

    def __init__(self, labels: Mapping[str, str], failing_headings: set[str]) -> None:
        self._labels = labels
        self._failing = failing_headings
        self.calls = 0

    def classify(self, heading: str, text: str, *, meta: object = None,
                 system: str = "") -> ClassifyResult:
        self.calls += 1
        if heading in self._failing:
            raise RuntimeError("simulated Azure content-filter rejection")
        return ClassifyResult(
            label=self._labels.get(heading, SectionType.OTHER.value),
            usage=LlmCallUsage(
                model="gpt-4o", input_tokens=10, output_tokens=5, duration_ms=50
            ),
        )


async def test_semantic_stage_degrades_a_failed_section_instead_of_failing(
    session_factory, store
) -> None:
    doc = await intake_document(
        pdf=f"%PDF-1.7\n%fake-pdf-body-{uuid.uuid4()}\n".encode(),
        filename="e.pdf",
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
                {"role": "title", "content": "ACME LTD"},
                {"role": "sectionHeading", "content": "Balance Sheet"},
                {"content": "Assets 100"},
                {"role": "sectionHeading", "content": "Risk Factors"},
                {"content": "flagged content"},
                {"role": "sectionHeading", "content": "Income Statement"},
                {"content": "Revenue 50"},
            ],
            "tables": [],
        }
    )
    flaky = _FlakySemanticClient(
        labels={
            "Balance Sheet": SectionType.BALANCE_SHEET.value,
            "Income Statement": SectionType.INCOME_STATEMENT.value,
        },
        failing_headings={"Risk Factors"},
    )

    reg = StageRegistry()
    reg.register(OcrStage())
    reg.register(NormalizeStage())
    reg.register(AstStage())
    reg.register(SemanticStage())
    resolver = DagResolver(reg.all())

    common = {
        "doc_id": doc.id, "correlation_id": "c1", "session_factory": session_factory,
        "store": store, "registry": reg, "resolver": resolver,
    }
    await run_stage(stage_name="ocr", run_id=str(uuid.uuid4()),
                     services={"ocr": fake_ocr}, **common)
    await run_stage(stage_name="normalize", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="ast", run_id=str(uuid.uuid4()), services={}, **common)
    # Must NOT raise -- the rejected section degrades instead of failing the stage.
    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()),
                     services={"semantic": flaky}, **common)

    assert flaky.calls == 3, "every section is still attempted, including the one after the failure"

    async with session_factory() as s:
        rows = await RegistryRepository(s).document_cost_by_source(doc.id, prices=PRICES)
        facts = await RegistryRepository(s).latest_runs(doc.id)
        run_facts = await RegistryRepository(s).runs_for_document(doc.id)

    assert facts["semantic"].status == "done"
    semantic_row = next(r for r in rows if r["source"] == "semantic_classify")
    assert semantic_row["call_count"] == 2, (
        "only the 2 successful calls bill; the rejected one bills nothing"
    )

    key = artifact_key(
        doc.id, "semantic", SemanticStage.version,
        derived_input_hash([run_facts["ast"].output_hash]),
    )
    body = await store.get_json(key)
    by_heading = {s["heading"]: s["type"] for s in body["sections"]}
    assert by_heading["Balance Sheet"] == "BALANCE_SHEET"
    assert by_heading["Income Statement"] == "INCOME_STATEMENT"
    assert by_heading["Risk Factors"] == "OTHER"  # degraded, not lost
    assert body["failed_sections"] == 1  # ...and the degradation is visible (#58)


class _DownSemanticClient:
    """A provider that is not answering at all: every classify() raises."""

    def __init__(self) -> None:
        self.calls = 0

    def classify(self, heading: str, text: str, *, meta: object = None,
                 system: str = "") -> ClassifyResult:
        self.calls += 1
        raise RuntimeError("simulated provider outage")


async def test_a_semantic_outage_fails_the_run_stores_nothing_and_recomputes(
    session_factory, store
) -> None:
    """#58: an outage used to finish `done` with every section OTHER, and that
    artifact was then a permanent cache hit. Now the run fails, no artifact is
    written under its key, and the next dispatch actually classifies."""
    doc = await intake_document(
        pdf=f"%PDF-1.7\n%fake-pdf-body-{uuid.uuid4()}\n".encode(),
        filename="f.pdf",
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
                {"role": "title", "content": "ACME LTD"},
                {"role": "sectionHeading", "content": "Balance Sheet"},
                {"content": "Assets 100"},
                {"role": "sectionHeading", "content": "Income Statement"},
                {"content": "Revenue 50"},
            ],
            "tables": [],
        }
    )

    reg = StageRegistry()
    reg.register(OcrStage())
    reg.register(NormalizeStage())
    reg.register(AstStage())
    reg.register(SemanticStage())
    resolver = DagResolver(reg.all())

    common = {
        "doc_id": doc.id, "correlation_id": "c1", "session_factory": session_factory,
        "store": store, "registry": reg, "resolver": resolver,
    }
    await run_stage(stage_name="ocr", run_id=str(uuid.uuid4()),
                     services={"ocr": fake_ocr}, **common)
    await run_stage(stage_name="normalize", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="ast", run_id=str(uuid.uuid4()), services={}, **common)

    with pytest.raises(SemanticClassificationError):
        await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()),
                         services={"semantic": _DownSemanticClient()}, **common)

    async with session_factory() as s:
        latest = await RegistryRepository(s).latest_runs(doc.id)
        run_facts = await RegistryRepository(s).runs_for_document(doc.id)
    assert latest["semantic"].status == "failed"
    key = artifact_key(
        doc.id, "semantic", SemanticStage.version,
        derived_input_hash([run_facts["ast"].output_hash]),
    )
    assert not await store.exists(key)

    healthy = FakeSemanticClient({
        "Balance Sheet": SectionType.BALANCE_SHEET.value,
        "Income Statement": SectionType.INCOME_STATEMENT.value,
    })
    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()),
                     services={"semantic": healthy}, **common)
    assert healthy.calls == 2, "the re-dispatch classified instead of hitting a cache"
    body = await store.get_json(key)
    assert {s["type"] for s in body["sections"]} == {"BALANCE_SHEET", "INCOME_STATEMENT"}
    assert body["failed_sections"] == 0


# --------------------------------------------------------------------------
# O4 (#105): a model-calling stage is its own trace
# --------------------------------------------------------------------------


async def test_the_semantic_stage_is_one_stage_trace(session_factory, store,
                                                     monkeypatch) -> None:
    """The real Azure semantic client (its SDK faked) behind the real model
    policy: the stage's run is a `stage.run` root, each classify call a
    generation under it with operation, prompt hash, tokens and the model
    build; the ledger rows join the same trace; a cache hit makes no trace.
    The Langfuse view names the trace `stage.semantic`, session = the Report."""
    from types import SimpleNamespace

    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from sqlalchemy import text

    import fdi.modules.documents.infrastructure.azure_semantic as semantic_mod
    from fdi.infrastructure.llm.model_policy import ModelCallPolicy
    from fdi.modules.documents.domain.semantic import CLASSIFY_PROMPT
    from fdi.observability import tracing
    from fdi.observability.langfuse import LangfuseConfig, LangfuseSpanProcessor

    class FakeSDK:
        def __init__(self, **_: object) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **_: object) -> object:
            msg = SimpleNamespace(content="BALANCE_SHEET", tool_calls=None)
            return SimpleNamespace(
                id="chatcmpl-s", model="gpt-4.1-2025-04-14", system_fingerprint=None,
                choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                usage=SimpleNamespace(prompt_tokens=50, completion_tokens=3))

    monkeypatch.setattr(semantic_mod, "AzureOpenAI", FakeSDK)
    client = semantic_mod.AzureOpenAIClient(
        endpoint="https://x", key="k", deployment="gpt41", model="gpt-4.1", api_version="v",
        policy=ModelCallPolicy(sleep=lambda _s: None))

    raw, mapped = InMemorySpanExporter(), InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(
        service="test", sample_ratio=0.0, exporter=raw,
        langfuse=LangfuseSpanProcessor(mapped, config=LangfuseConfig(
            host="http://lf", public_key="p", secret_key="s"), batch=False))
    try:
        doc = await intake_document(
            pdf=f"%PDF-1.7\n%trace-{uuid.uuid4()}\n".encode(), filename="t.pdf",
            doc_key=str(uuid.uuid4()), content_type="application/pdf",
            session_factory=session_factory, store=store)
        reg = StageRegistry()
        for stage in (OcrStage(), NormalizeStage(), AstStage(), SemanticStage()):
            reg.register(stage)
        common = {"doc_id": doc.id, "correlation_id": "corr-trace",
                  "session_factory": session_factory, "store": store, "registry": reg,
                  "resolver": DagResolver(reg.all())}
        ocr = FakeOcrClient({"content": "ACME", "pages": [{"pageNumber": 1, "lines": [],
                                                            "words": []}],
                             "paragraphs": [{"role": "sectionHeading",
                                             "content": "Balance Sheet"},
                                            {"content": "Assets 100"}], "tables": []})
        await run_stage(stage_name="ocr", run_id=str(uuid.uuid4()),
                        services={"ocr": ocr}, **common)
        await run_stage(stage_name="normalize", run_id=str(uuid.uuid4()), services={},
                        **common)
        await run_stage(stage_name="ast", run_id=str(uuid.uuid4()), services={}, **common)
        stage_run_id = str(uuid.uuid4())
        await run_stage(stage_name="semantic", run_id=stage_run_id,
                        services={"semantic": client}, **common)
        await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()),  # cache hit
                        services={"semantic": client}, **common)
    finally:
        tracing.reset_tracing()

    spans = raw.get_finished_spans()
    (root,) = [s for s in spans if s.name == "stage.run"]  # one: the hit makes none
    assert root.parent is None or not root.parent.is_remote
    attrs = dict(root.attributes or {})
    assert (attrs["fdi.stage"], attrs["fdi.doc_id"], attrs["fdi.stage_run_id"]) == (
        "semantic", doc.id, stage_run_id)
    assert attrs["fdi.correlation_id"] == "corr-trace"
    calls = [s for s in spans if s.name == "model.call"]
    assert calls and all(s.parent is not None and s.parent.span_id == root.context.span_id
                         for s in calls)
    for c in calls:
        a = dict(c.attributes or {})
        assert a["fdi.operation"] == "semantic.classify"
        assert a["fdi.prompt.hash"] == CLASSIFY_PROMPT.hash
        assert (a["gen_ai.usage.input_tokens"], a["gen_ai.usage.output_tokens"]) == (50, 3)
        assert a["gen_ai.response.model"] == "gpt-4.1-2025-04-14"
    async with session_factory() as s:
        ledger = (await s.execute(text(
            "SELECT trace_id FROM llm_usage_event WHERE stage_run_id = :r"),
            {"r": stage_run_id})).scalars().all()
    assert ledger and set(ledger) == {f"{root.context.trace_id:032x}"}

    # As Langfuse sees it: one `stage.semantic` trace, sessioned by the Report.
    view = [dict(s.attributes or {}) for s in mapped.get_finished_spans()]
    assert {v["langfuse.trace.name"] for v in view} == {"stage.semantic"}
    assert {v["langfuse.session.id"] for v in view} == {doc.id}
    assert list(view[-1]["langfuse.trace.tags"]) == ["stage:semantic", "env:local"]  # type: ignore[call-overload]
    assert sorted(str(v["langfuse.observation.type"]) for v in view) == sorted(
        ["chain"] + ["generation"] * len(calls))


# --- registry R2 (#118, spec sec 5.2/5.3): the stage pins its versions -------
#
# The registry tables are shared with other modules (the seed tests wipe
# them), so each test seeds what it needs itself.


async def _seeded_registry(session_factory):  # type: ignore[no-untyped-def]
    """The registry as a fresh deploy leaves it, and an uncached resolver
    over it (every pin reads what is live now)."""
    from sqlalchemy import delete

    from fdi.modules.llmops.models import ModelConfigRow, PromptVersionRow
    from fdi.modules.llmops.services.registry.resolver import LlmRegistry, fallback_versions
    from fdi.modules.llmops.services.registry.seed import seed_registry
    from fdi.platform.config import get_settings
    from fdi.workers.composition import ALL_PROMPTS

    async with session_factory() as s:
        await s.execute(delete(PromptVersionRow))
        await s.execute(delete(ModelConfigRow))
        await seed_registry(s, get_settings(), ALL_PROMPTS, code_revision=None)
        await s.commit()
    return LlmRegistry(session_factory, refresh_seconds=0.0,
                       fallback=fallback_versions(get_settings(), ALL_PROMPTS))


async def _through_ast(session_factory, store):  # type: ignore[no-untyped-def]
    doc = await intake_document(
        pdf=f"%PDF-1.7\n%registry-{uuid.uuid4()}\n".encode(), filename="r.pdf",
        doc_key=str(uuid.uuid4()), content_type="application/pdf",
        session_factory=session_factory, store=store)
    reg = StageRegistry()
    for stage in (OcrStage(), NormalizeStage(), AstStage(), SemanticStage()):
        reg.register(stage)
    common = {"doc_id": doc.id, "correlation_id": "c-reg", "session_factory": session_factory,
              "store": store, "registry": reg, "resolver": DagResolver(reg.all())}
    ocr = FakeOcrClient({"content": "ACME", "pages": [{"pageNumber": 1, "lines": [],
                                                        "words": []}],
                         "paragraphs": [{"role": "sectionHeading", "content": "Balance Sheet"},
                                        {"content": "Assets 100"}], "tables": []})
    await run_stage(stage_name="ocr", run_id=str(uuid.uuid4()), services={"ocr": ocr}, **common)
    await run_stage(stage_name="normalize", run_id=str(uuid.uuid4()), services={}, **common)
    await run_stage(stage_name="ast", run_id=str(uuid.uuid4()), services={}, **common)
    return doc, common


async def _semantic_runs(session_factory, doc_id: str) -> list[str]:  # type: ignore[no-untyped-def]
    from sqlalchemy import text

    async with session_factory() as s:
        return list((await s.execute(text(
            "SELECT artifact_key FROM stage_run WHERE doc_id = :d AND stage_name = 'semantic' "
            "AND status = 'done' ORDER BY created_at"), {"d": doc_id})).scalars())


async def test_seeded_semantic_key_is_unchanged(session_factory, store, stub_fdi_env) -> None:
    """Deploying the registry re-pays nothing: with the seeded v0 pinned, the
    artifact key is the one computed without any registry."""
    from fdi.modules.documents.domain.semantic import CLASSIFY_PROMPT
    from fdi.shared.llm.call import Operation

    registry = await _seeded_registry(session_factory)
    doc, common = await _through_ast(session_factory, store)
    fake = FakeSemanticClient({"Balance Sheet": SectionType.BALANCE_SHEET.value})

    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()),
                    services={"semantic": fake, "llm_registry": registry}, **common)

    async with session_factory() as s:
        facts = await RegistryRepository(s).runs_for_document(doc.id)
    without_registry = artifact_key(doc.id, "semantic", SemanticStage.version,
                                    derived_input_hash([facts["ast"].output_hash]))
    assert await _semantic_runs(session_factory, doc.id) == [without_registry]
    assert SemanticStage().key_material({"llm_pinned": await registry.pin()}) == ""
    assert fake.systems == [CLASSIFY_PROMPT.text]
    (meta,) = fake.metas
    assert (meta.prompt_version, meta.prompt_hash) == (0, CLASSIFY_PROMPT.hash)
    assert meta.model is not None and meta.model.version == 1
    assert meta.operation is Operation.SEMANTIC_CLASSIFY


async def test_new_semantic_version_misses_the_cache(session_factory, store,
                                                     stub_fdi_env) -> None:
    """A new live `semantic_classify` version re-keys the stage: the same
    Report's semantic run computes a new key and calls the model again,
    with the new text."""
    from fdi.modules.llmops.repository import LlmRegistryRepository

    registry = await _seeded_registry(session_factory)
    doc, common = await _through_ast(session_factory, store)
    fake = FakeSemanticClient({"Balance Sheet": SectionType.BALANCE_SHEET.value})
    services = {"semantic": fake, "llm_registry": registry}
    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()), services=services,
                    **common)

    from fdi.modules.documents.domain.semantic import CLASSIFY_PROMPT
    newer = CLASSIFY_PROMPT.text + "\nRegistry test: a newer classifier rule."
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        draft = await repo.create_prompt_draft("semantic_classify", newer, origin="screen",
                                               user_id=None, note=None)
        await repo.make_live("prompt", draft.id, user_id=None, eval_run_id=None)
        await s.commit()

    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()), services=services,
                    **common)
    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()), services=services,
                    **common)  # the new key is now cached

    keys = await _semantic_runs(session_factory, doc.id)
    assert len(keys) == 3 and keys[0] != keys[1] == keys[2]
    assert fake.calls == 2, "the new version called the model once more, then cached"
    assert fake.systems == [CLASSIFY_PROMPT.text, newer]
    assert fake.metas[-1].prompt_version == draft.version


async def test_an_approved_code_version_rekeys_and_a_rollback_restores_the_seed_key(
    session_factory, store, stub_fdi_env, monkeypatch
) -> None:
    """Seed-ness is the pinned ROW's origin, not a comparison with the code.
    The default code-change path -- the code moves to v1, its code draft is
    approved -- pins text EQUAL to the code, and still must not hit the v0
    key; rolling back to the seed row brings the seed key (and its cache)
    back."""
    from fdi.modules.documents.domain.semantic import CLASSIFY_PROMPT
    from fdi.modules.llmops.repository import LlmRegistryRepository

    registry = await _seeded_registry(session_factory)
    doc, common = await _through_ast(session_factory, store)
    fake = FakeSemanticClient({"Balance Sheet": SectionType.BALANCE_SHEET.value})
    services = {"semantic": fake, "llm_registry": registry}
    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()), services=services,
                    **common)

    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        seed_row = (await repo.live_prompts())["semantic_classify"]
        # The code caught up: its draft's text is exactly what the code now holds.
        draft = await repo.create_prompt_draft("semantic_classify", CLASSIFY_PROMPT.text,
                                               origin="code", user_id=None, note=None)
        await repo.make_live("prompt", draft.id, user_id=None, eval_run_id=None)
        await s.commit()
    # ...and the code bumped its version to the approved one: the pin now
    # equals the code prompt exactly (same version, same text).
    from fdi.modules.documents.stages import semantic as semantic_stage_mod
    from fdi.shared.llm.call import Prompt
    monkeypatch.setattr(semantic_stage_mod, "CLASSIFY_PROMPT",
                        Prompt("semantic_classify", draft.version, CLASSIFY_PROMPT.text))
    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()), services=services,
                    **common)

    async with session_factory() as s:
        await LlmRegistryRepository(s).rollback("prompt", seed_row.id, user_id=None)
        await s.commit()
    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()), services=services,
                    **common)

    seed_key, approved_key, rolled_back_key = await _semantic_runs(session_factory, doc.id)
    assert approved_key != seed_key, "an approved version never serves the seed key"
    assert rolled_back_key == seed_key
    assert fake.calls == 2, "the rollback is a cache hit on the seed artifact"
    assert fake.metas[-1].prompt_version == draft.version


async def test_a_seed_row_the_code_drifted_from_keeps_the_seed_key(
    session_factory, store, stub_fdi_env
) -> None:
    """Prod after a prompt-editing deploy: live is still the seed row, whose
    text the code no longer has. The key stays the seed key (nothing re-pays)
    and the call sends the live seed row's text."""
    from sqlalchemy import update

    from fdi.modules.llmops.models import PromptVersionRow
    from fdi.shared.llm.call import prompt_hash

    registry = await _seeded_registry(session_factory)
    before_deploy = "The classifier text before the deploy. Answer with one label."
    async with session_factory() as s:
        await s.execute(update(PromptVersionRow).where(
            PromptVersionRow.prompt_name == "semantic_classify",
            PromptVersionRow.status == "live").values(
                text=before_deploy, hash=prompt_hash(before_deploy)))
        await s.commit()
    doc, common = await _through_ast(session_factory, store)
    fake = FakeSemanticClient({"Balance Sheet": SectionType.BALANCE_SHEET.value})
    await run_stage(stage_name="semantic", run_id=str(uuid.uuid4()),
                    services={"semantic": fake, "llm_registry": registry}, **common)

    async with session_factory() as s:
        facts = await RegistryRepository(s).runs_for_document(doc.id)
    seed_key = artifact_key(doc.id, "semantic", SemanticStage.version,
                            derived_input_hash([facts["ast"].output_hash]))
    assert await _semantic_runs(session_factory, doc.id) == [seed_key]
    assert fake.systems == [before_deploy]
