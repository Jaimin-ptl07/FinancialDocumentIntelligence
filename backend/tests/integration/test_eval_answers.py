"""The answer-quality harness end to end: `run_eval` drives the `/ask`
adapter against the in-process app over HTTP -- login, submit, poll
`/jobs/{id}`, read `/result` -- with a scripted FakeAgentClient whose first
answer comes after one REAL `search` tool call over fixture artifacts
(test_ask.py's pattern). NO Azure call anywhere in this file.

No Celery worker consumes the test broker, so the adapter's poll wait is
where the test plays the worker: it runs every queued `ask` job eagerly,
exactly as test_jobs.py does after a submit."""

import contextlib
import json
import sys
import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from fdi.core.agent import AgentResponse, ToolCall
from fdi.core.benchmark import parse_benchmark
from fdi.infrastructure.db.engine import make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import run_stage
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
from fdi.pipeline.agent import FakeAgentClient
from fdi.pipeline.embeddings import FakeEmbeddingClient
from fdi.pipeline.stages.chunks import ChunksStage
from fdi.pipeline.stages.embedding import EmbeddingStage
from fdi.pipeline.stages.index import IndexStage
from fdi.pipeline.vectorstore import FakeVectorStore
from fdi.platform.config import get_settings
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.conftest import job_services

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from eval_answers import AskJobAdapter, run_eval  # noqa: E402

pytestmark = pytest.mark.integration


@pytest.fixture
def session_factory(migrated_engine):
    return make_session_factory(migrated_engine)


@pytest.fixture
async def store(minio_client):
    """The APP's bucket, so what the eager runner writes the app reads."""
    s = ArtifactStore(minio_client, bucket="artifacts")
    await s.ensure_bucket()
    return s


@pytest.fixture
async def indexed_doc(session_factory, store):
    """One fully-processed, indexed document whose text states Total Assets
    100 next to a fresh uuid4 marker (the session-scoped DB is shared)."""
    marker = uuid.uuid4().hex
    reg = StageRegistry()
    for stage in (OcrStage(), NormalizeStage(), AstStage(), SemanticStage(), GraphStage(),
                  ProvenanceStage(), StructureStage(), BasisStage(), ChunksStage(),
                  EmbeddingStage(), IndexStage()):
        reg.register(stage)
    embedder = FakeEmbeddingClient(dim=8)
    vector_store = FakeVectorStore()
    doc = await intake_document(
        pdf=f"%PDF-1.7\n%fake-{uuid.uuid4()}\n".encode(), filename="bs.pdf",
        doc_key=f"acme-{marker}", content_type="application/pdf",
        session_factory=session_factory, store=store,
    )
    common = {"doc_id": doc.id, "correlation_id": "c1", "session_factory": session_factory,
              "store": store, "registry": reg, "resolver": DagResolver(reg.all())}
    services = {
        "ocr": {"ocr": FakeOcrClient({
            "content": "ACME",
            "pages": [{"pageNumber": 1, "lines": [], "words": []}],
            # On page 1, so the search hit cites the item's gold evidence page.
            "paragraphs": [
                {"role": "sectionHeading", "content": "Balance Sheet",
                 "boundingRegions": [{"pageNumber": 1, "polygon": []}]},
                {"content": f"Total Assets 100 {marker}",
                 "boundingRegions": [{"pageNumber": 1, "polygon": []}]},
            ],
            "tables": [],
        })},
        "semantic": {"semantic": FakeSemanticClient({"Balance Sheet": "BALANCE_SHEET"})},
        "embedding": {"embedder": embedder},
        "index": {"vector_store": vector_store},
    }
    for name in ("ocr", "normalize", "ast", "semantic", "structure", "graph", "provenance",
                 "basis", "chunks", "embedding", "index"):
        await run_stage(stage_name=name, run_id=str(uuid.uuid4()),
                        services=services.get(name, {}), **common)
    return doc, marker, embedder, vector_store


@pytest.fixture
def app_factory(postgres_url, minio_endpoint, amqp_url, redis_url, monkeypatch):
    """`create_app` wired to the real containers (test_jobs.py's env)."""
    from fdi.api.app import create_app

    def _make():
        for key, value in {
            "FDI_DATABASE_URL": postgres_url, "FDI_BROKER_URL": amqp_url,
            "FDI_RESULT_BACKEND": redis_url, "FDI_S3_ENDPOINT": minio_endpoint,
            "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
            "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
        }.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        return create_app()

    return _make


def _benchmark(doc_key: str):
    def item(n: int) -> dict[str, object]:
        return {
            "id": f"fact_lookup:acme:q{n}", "kind": "fact_lookup",
            "question": f"What were ACME's total assets? (q{n})", "doc_keys": [doc_key],
            "gold": {"answerable": True,
                     "values": [{"value": 100.0, "unit": "INR crore", "tolerance": 0.5}],
                     "evidence": [{"doc_key": doc_key, "page": 1}]},
        }

    return parse_benchmark({"version": "v-e2e", "items": [item(n) for n in range(4)]})


async def test_run_eval_scores_ask_answers_end_to_end(
    session_factory, store, indexed_doc, invitee, app_factory, tmp_path,
) -> None:
    from fdi.api.agents_deps import get_agent_client
    from fdi.api.retrieval_deps import get_embedder, get_vector_store
    from fdi.modules.jobs import execute_job

    doc, marker, embedder, vector_store = indexed_doc
    agent = FakeAgentClient([
        # q0: one real search, then the right figure in Indian style.
        AgentResponse(tool_calls=[ToolCall(
            id="c1", name="search", arguments={"query": f"Total Assets 100 {marker}"},
        )]),
        AgentResponse(content="ACME's total assets were ₹100 crore (Balance Sheet, p.1)."),
        # q1: a wrong figure.
        AgentResponse(content="ACME's total assets were ₹90 crore."),
        # q2: right, restated in another scale (1,000 million = 100 crore).
        AgentResponse(content="Total assets: INR 1,000 million."),
        # q3: the script is exhausted -> the job fails -> a failed item.
    ])

    app = app_factory()
    app.dependency_overrides.update({
        get_agent_client: lambda: agent,
        get_embedder: lambda: embedder,
        get_vector_store: lambda: vector_store,
    })

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http,
    ):

        async def play_worker(_interval: float) -> None:
            queued = (await http.get("/jobs", params={"kind": "ask"})).json()["jobs"]
            for job in queued:
                if job["status"] != "queued":
                    continue
                services = job_services(session_factory, store, agent_client=agent,
                                        embedder=embedder, vector_store=vector_store)
                # A failure is recorded on the job; a worker would only log it.
                with contextlib.suppress(AssertionError):
                    await execute_job(job["job_id"], services)

        adapter = AskJobAdapter(http, poll_interval=0.0, sleep=play_worker)
        await adapter.login(*invitee)
        stamp = {"benchmark_version": "v-e2e", "git_commit": "abc123",
                 "endpoint": "http://test", "mode": "ask"}
        report = await run_eval(
            _benchmark(doc.doc_key), adapter, limit=None, stamp=stamp, out_dir=tmp_path,
        )

    # The real search tool ran over the fixture: its hit went back to the model.
    tool_message = agent.calls[1][0][-1]
    assert tool_message["role"] == "tool"
    assert marker in str(tool_message["content"])

    assert [i.status for i in report.items] == ["correct", "wrong", "correct", "failed"]
    assert "FakeAgentClient exhausted" in report.items[3].reason
    assert (report.overall.run, report.overall.correct) == (4, 2)
    # q0's search hit cites the gold page; q2 is right but cites nothing.
    assert [i.completed for i in report.items] == [True, False, False, False]
    assert report.items[0].valid_citations >= 1
    assert report.items[2].citations == 0
    assert report.overall.completion_rate == 0.25

    body = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert body["stamp"] == stamp
    assert body["benchmark_size"] == 4
    assert body["by_kind"]["fact_lookup"]["accuracy"] == 0.5
    assert body["items"][0]["answer"].startswith("ACME's total assets were ₹100 crore")
    assert body["items"][1]["reason"] == "100 INR crore not stated"
    assert body["items"][0]["completed"] is True
    assert body["items"][2]["completed"] is False
    # The real /ask tool trace, normalised to tool names: q0 searched once.
    assert body["items"][0]["tools_called"] == ["search"]
    assert body["items"][1]["tools_called"] == []
    assert body["by_kind"]["fact_lookup"]["completion_rate"] == 0.25
    # Usage was read back through the real GET /jobs/{id}/usage: the
    # fake model reports none, so each item is priced, at zero.
    assert body["items"][0]["job_id"]
    assert (body["items"][0]["input_tokens"], body["items"][0]["cost_inr"]) == (0, 0.0)
    assert body["cost"]["items_without_usage"] == 0
    assert body["cost"]["completed"] == 1

    summary = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "`abc123`" in summary
    assert "| fact_lookup | 4 | 2 | 1 | 1 | 50.0% |" in summary
    assert "| fact_lookup | 4 | 1 | 25.0% | 1 | 25.0% |" in summary
    assert "`fact_lookup:acme:q2`" in summary.split("## Correct but not completed")[1]


async def test_a_job_that_never_finishes_times_out_and_the_run_continues(
    invitee, app_factory, tmp_path,
) -> None:
    """Nobody plays the worker here: the first job stays queued past its
    timeout, and -- one job in flight per Invitee -- the second submission
    is refused. Both are recorded as failed items with their reasons."""
    from fdi.api.agents_deps import get_agent_client

    app = app_factory()
    app.dependency_overrides[get_agent_client] = lambda: FakeAgentClient([])

    async def no_wait(_interval: float) -> None:
        return None

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http,
    ):
        adapter = AskJobAdapter(http, poll_interval=0.0, timeout=0.0, sleep=no_wait)
        await adapter.login(*invitee)
        report = await run_eval(
            _benchmark("acme"), adapter, limit=2, stamp={}, out_dir=tmp_path,
        )

    assert [i.status for i in report.items] == ["failed", "failed"]
    assert "timed out after 0s" in report.items[0].reason
    assert "still queued" in report.items[0].reason
    assert report.items[1].reason.startswith("POST /ask returned 429")


async def test_the_azure_judge_bills_each_call_under_eval_judge(session_factory) -> None:
    """The judge's Azure client is faked; the usage ledger is real. Its call
    lands in llm_usage_event under `eval_judge`, correlated by the run, and
    the next run's estimate prices it at the configured rates."""
    from eval_answers import AzureJudge

    from fdi.shared.llm.pricing import LlmCallUsage

    item = parse_benchmark({"version": "v-test", "items": [{
        "id": "research:acme:r0", "kind": "research", "question": "What does the note say?",
        "gold": {"answerable": True, "evidence": [{"doc_key": "acme-2025-26", "page": 31}],
                 "required_claims": ["Interest is the largest component."]},
    }]}).items[0]
    reply = json.dumps({"claims": [{"index": 0, "supported": True, "reason": "note 26"}]})
    client = FakeAgentClient([AgentResponse(content=reply, usage=LlmCallUsage(
        model="gpt-4o", input_tokens=4_000, output_tokens=100, duration_ms=900,
    ))])
    run_id = str(uuid.uuid4())
    from fdi.platform.config import Settings

    settings = Settings(
        database_url="postgresql+asyncpg://u:p@h:5432/db",  # unused: sessions injected
        broker_url="amqp://guest:guest@h:5672/%2F", result_backend="redis://h:6379/0",
        s3_endpoint="h:9000", s3_access_key="ak", s3_secret_key="sk",
        auth_secret=TEST_SIGNING_SECRET, gpt_deployment="judge-dep",
        llm_input_cost_per_mtok_usd=2.5, llm_output_cost_per_mtok_usd=10.0,
        usd_to_inr_rate=95.0,
    )
    judge = AzureJudge(settings, client, run_id, sessions=session_factory)

    judged = await judge.judge(item, "Interest is the largest component.", ['{"rows": []}'])

    assert [v.supported for v in judged.judgement.verdicts] == [True]
    assert client.calls[0][1] == []  # a plain completion: no tools offered
    # 4,000 x $2.5/M + 100 x $10/M = $0.011 -> x 95 = INR 1.045.
    assert judged.usage is not None
    assert judged.usage.cost_inr == pytest.approx(1.045)
    async with session_factory() as s:
        from sqlalchemy import select

        from fdi.modules.usage.models import LlmUsageEvent

        rows = (await s.execute(
            select(LlmUsageEvent).where(LlmUsageEvent.correlation_id == run_id)
        )).scalars().all()
    assert [(r.source, r.input_tokens, r.output_tokens) for r in rows] == [
        ("eval_judge", 4_000, 100)
    ]
    assert (await judge.recent_costs())[0] == pytest.approx(1.045)
    assert judge.name == "azure-openai:judge-dep"


async def test_each_judge_call_is_an_eval_judge_trace(session_factory) -> None:
    """O4 (#105): a judge call is its own `eval.judge` trace -- tagged `eval`,
    its session the eval run, the generation under it -- and the judgement
    carries the trace id that report.json records."""
    from eval_answers import AzureJudge
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from fdi.observability import tracing
    from fdi.observability.langfuse import LangfuseConfig, LangfuseSpanProcessor
    from fdi.platform.config import Settings
    from fdi.shared.llm.pricing import LlmCallUsage
    from tests.harness.faults import FlakyModel

    item = parse_benchmark({"version": "v-test", "items": [{
        "id": "research:acme:r9", "kind": "research", "question": "What does the note say?",
        "gold": {"answerable": True, "evidence": [{"doc_key": "acme-2025-26", "page": 31}],
                 "required_claims": ["Interest is the largest component."]},
    }]}).items[0]
    reply = json.dumps({"claims": [{"index": 0, "supported": True, "reason": "note 26"}]})
    inner = FakeAgentClient([AgentResponse(content=reply, usage=LlmCallUsage(
        model="gpt-4.1", input_tokens=4_000, output_tokens=100, duration_ms=900))])
    run_id = str(uuid.uuid4())
    settings = Settings(
        database_url="postgresql+asyncpg://u:p@h:5432/db", broker_url="amqp://g:g@h:5672/%2F",
        result_backend="redis://h:6379/0", s3_endpoint="h:9000", s3_access_key="ak",
        s3_secret_key="sk", auth_secret=TEST_SIGNING_SECRET, gpt_deployment="judge-dep")
    judge = AzureJudge(settings, FlakyModel(inner, lambda _i: []), run_id,
                       sessions=session_factory)

    raw, mapped = InMemorySpanExporter(), InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(
        service="test", sample_ratio=0.0, exporter=raw,
        langfuse=LangfuseSpanProcessor(mapped, config=LangfuseConfig(
            host="http://lf", public_key="p", secret_key="s"), batch=False))
    try:
        judged = await judge.judge(item, "Interest is the largest component.", ["{}"])
    finally:
        tracing.reset_tracing()

    spans = raw.get_finished_spans()
    (root,) = [s for s in spans if s.name == "eval.judge"]
    assert root.parent is None
    assert dict(root.attributes or {})["fdi.eval_item"] == "research:acme:r9"
    assert judged.trace_id == f"{root.context.trace_id:032x}"
    (call,) = [s for s in spans if s.name == "model.call"]
    assert call.parent is not None and call.parent.span_id == root.context.span_id
    assert dict(call.attributes or {})["fdi.operation"] == "eval.judge"
    view = [dict(s.attributes or {}) for s in mapped.get_finished_spans()]
    assert {v["langfuse.trace.name"] for v in view} == {"eval.judge"}
    assert all("eval" in list(v["langfuse.trace.tags"]) for v in view)  # type: ignore[call-overload]
    assert {v["langfuse.session.id"] for v in view} == {run_id}
