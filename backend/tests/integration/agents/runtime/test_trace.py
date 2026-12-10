"""One trace explains a whole investigation (S10, design §17.7): a scripted
supervisor run -- submitted under a request span, executed by the runtime --
yields ONE connected trace with every hop (run, graph nodes, specialists,
tools, the retrieval service, Postgres, the model call), every span carrying
the run's correlation attributes, and no content anywhere."""

import uuid
from collections.abc import Iterator

import pytest
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.observability import tracing
from tests.integration.agents.runtime.conftest import BIG_BUDGET
from tests.integration.agents.runtime.hardening_support import FlakyModel, rate_limited
from tests.integration.agents.runtime.supervisor_support import (
    Acme,
    RoleAgent,
    call,
    reply,
    seed_acme,
    text,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    tracing.reset_tracing()
    provider = tracing.configure_tracing(service="test", sample_ratio=1.0, exporter=exporter)
    instrumentor = AsyncPGInstrumentor()  # type: ignore[no-untyped-call]
    instrumentor.instrument(tracer_provider=provider)
    yield exporter
    instrumentor.uninstrument()
    tracing.reset_tracing()


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


async def test_one_connected_trace_explains_a_run(session_factory, make_runtime, user_id,
                                                  acme, spans) -> None:
    claim = {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
             "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
             "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
             "unit": "crore"}
    inner = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": [call("search_company_documents", query="revenue from operations"),
                     call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                     reply({"claims": [claim]})],
        "synthesize": [text("Revenue was ₹2,67,021 crore [1].")],
    })
    # The first model call is rate-limited once: the policy's retry is on the trace.
    model = FlakyModel(inner, lambda i: [rate_limited()] if i == 0 else [])

    with tracing.span("POST /ask"):  # the submitting request
        async with session_factory() as s:
            submitted = await AgentRunService.submit(
                s, SupervisorGraph(), user_id=user_id, request="ACME revenue FY2025-26?",
                params={}, base_budget=BIG_BUDGET, correlation_id=str(uuid.uuid4()))
            await s.commit()
    runtime = make_runtime(model, graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    assert await runtime.execute(submitted.run_id, 1) == "completed"

    finished = spans.get_finished_spans()
    request = next(s for s in finished if s.name == "POST /ask")
    trace = [s for s in finished if s.context.trace_id == request.context.trace_id]
    names = {s.name for s in trace}
    # Every hop of design §13.5, in the submitting request's trace.
    assert {"agent.run", "agent.node", "agent.specialist", "agent.tool", "model.call",
            "service.retrieval"} <= names, names
    assert any(s.attributes and s.attributes.get("db.system") == "postgresql" for s in trace)
    nodes = {s.attributes["fdi.node"] for s in trace if s.name == "agent.node"}  # type: ignore[index]
    assert {"understand", "research", "verify", "synthesize"} <= nodes
    tools = {s.attributes["fdi.tool"] for s in trace if s.name == "agent.tool"}  # type: ignore[index]
    assert tools == {"search_company_documents", "get_financial_fact"}
    # Connected: every span but the root has its parent in the trace.
    ids = {s.context.span_id for s in trace}
    assert all(s.parent is None or s.parent.span_id in ids for s in trace)
    assert [s for s in trace if s.parent is None] == [request]

    # Correlation attributes on every span of the run, the task on specialist work.
    run = next(s for s in trace if s.name == "agent.run")
    under = {run.context.span_id}
    for s in sorted(trace, key=lambda x: x.start_time or 0):
        if s.parent is not None and s.parent.span_id in under:
            under.add(s.context.span_id)
    run_spans = [s for s in trace if s.context.span_id in under]
    assert len(run_spans) > 20
    assert all((s.attributes or {}).get("fdi.agent_run_id") == submitted.run_id
               for s in run_spans)
    assert all((s.attributes or {}).get("fdi.invitee_id") == user_id for s in run_spans)
    assert all((s.attributes or {}).get("fdi.agent_task_id") for s in trace
               if s.name == "agent.tool")
    retried = [s for s in trace if s.name == "model.call"
               and (s.attributes or {}).get("fdi.model.attempts") == 2]
    assert retried and retried[0].attributes["fdi.model.retry_reason"] == "rate_limited"  # type: ignore[index]

    # #102: every ledger row of the run joins this trace, at its own model.call span.
    from sqlalchemy import text as sa_text

    async with session_factory() as s:
        ledger = (await s.execute(sa_text(
            "SELECT trace_id, span_id FROM llm_usage_event WHERE agent_run_id = :r"),
            {"r": submitted.run_id})).all()
    calls = {f"{s.context.span_id:016x}" for s in trace if s.name == "model.call"}
    assert ledger and {r.trace_id for r in ledger} == {f"{request.context.trace_id:032x}"}
    assert {r.span_id for r in ledger} <= calls

    # No content: no prompt, answer, argument or Report text on any span.
    for s in trace:
        for key, value in (s.attributes or {}).items():
            assert not key.startswith("fdi.content."), key
            assert "2,67,021" not in str(value) and "revenue from operations" not in str(value)


# --------------------------------------------------------------------------
# O2 (#103): generations and context provenance
# --------------------------------------------------------------------------


async def _scripted_research_run(session_factory, make_runtime, user_id, acme: Acme,  # type: ignore[no-untyped-def]
                                 spans: InMemorySpanExporter) -> list:  # type: ignore[type-arg]
    """A scripted lookup -- understand, two research tool calls then
    findings, synthesize -- behind the real model-call policy. Returns the
    run's finished spans."""
    claim = {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
             "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
             "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
             "unit": "crore"}
    inner = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": [call("search_company_documents", query="revenue from operations"),
                     call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                     reply({"claims": [claim]})],
        "synthesize": [text("Revenue was ₹2,67,021 crore [1].")],
    })
    async with session_factory() as s:
        submitted = await AgentRunService.submit(
            s, SupervisorGraph(), user_id=user_id, request="ACME revenue FY2025-26?",
            params={}, base_budget=BIG_BUDGET, correlation_id=str(uuid.uuid4()))
        await s.commit()
    runtime = make_runtime(FlakyModel(inner, lambda _i: []),
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    assert await runtime.execute(submitted.run_id, 1) == "completed"
    return [s for s in spans.get_finished_spans()
            if (s.attributes or {}).get("fdi.agent_run_id") == submitted.run_id]


async def test_generation_span_attributes(session_factory, make_runtime, user_id, acme,
                                          spans) -> None:
    from tests.harness.faults import SERVED_MODEL

    run = await _scripted_research_run(session_factory, make_runtime, user_id, acme, spans)
    calls = [dict(s.attributes or {}) for s in run if s.name == "model.call"]
    by_op: dict[str, list[dict[str, object]]] = {}
    for a in calls:
        by_op.setdefault(str(a["fdi.operation"]), []).append(a)
    assert {"understand", "research.turn", "synthesize"} <= by_op.keys(), by_op.keys()
    for a in calls:
        assert a["gen_ai.operation.name"] == "chat"
        assert a["gen_ai.response.model"] == SERVED_MODEL
        assert a["fdi.status"] == "ok"
        assert a["fdi.prompt.name"] and isinstance(a["fdi.prompt.version"], int)
        assert len(str(a["fdi.prompt.hash"])) == 12
        assert "fdi.llm.tools_offered" in a and "fdi.llm.reply_kind" in a

    (understand,) = by_op["understand"]
    assert understand["fdi.llm.tools_offered"] == 0 and understand["fdi.llm.json_ok"] is True
    first, second, findings = sorted(by_op["research.turn"], key=lambda a: int(a["fdi.step"]))  # type: ignore[call-overload]
    # The first turn must call a tool; it was offered them and did.
    assert int(first["fdi.llm.tools_offered"]) > 0 and first["fdi.llm.tool_choice"] == "required"  # type: ignore[call-overload]
    assert (first["fdi.llm.reply_kind"], first["fdi.llm.tool_calls"]) == ("tool_calls", 1)
    assert "fdi.llm.json_ok" not in first  # a tool-call turn has no JSON to parse
    assert second["fdi.llm.tool_choice"] == "auto"
    assert findings["fdi.llm.reply_kind"] == "content" and findings["fdi.llm.json_ok"] is True
    assert findings["fdi.agent"] == "research"
    (synthesize,) = by_op["synthesize"]
    assert "fdi.llm.json_ok" not in synthesize  # prose is the expected reply

    # The turn's context, on its `agent.specialist` span.
    thinks = [dict(s.attributes or {}) for s in run if s.name == "agent.specialist"
              and (s.attributes or {}).get("fdi.operation") == "think"]
    assert sorted(int(a["fdi.context.rounds"]) for a in thinks) == [0, 1, 2]  # type: ignore[call-overload]
    assert all(int(a["fdi.context.chars"]) > 0 for a in thinks)  # type: ignore[call-overload]
    # The deterministic checks and the guardrail are their own spans.
    (verify,) = [dict(s.attributes or {}) for s in run if s.name == "verify.figures"]
    assert (verify["fdi.claims.checked"], verify["fdi.claims.verified"]) == (1, 1)
    assert list(verify["fdi.claims.failed_checks"]) == []  # type: ignore[call-overload]
    (policy,) = [dict(s.attributes or {}) for s in run if s.name == "answer.policy"]
    assert policy["fdi.policy.replaced"] is False and policy["fdi.answer.kind"] == "answer"
    scope = next(dict(s.attributes or {}) for s in run if s.name == "agent.node"
                 and (s.attributes or {}).get("fdi.node") == "scope")
    assert scope["fdi.scope.companies"] == 1 and scope["fdi.scope.restricted"] is False


async def test_tool_span_provenance(session_factory, make_runtime, user_id, acme,
                                    spans) -> None:
    run = await _scripted_research_run(session_factory, make_runtime, user_id, acme, spans)
    tools = {str((s.attributes or {})["fdi.tool"]): dict(s.attributes or {})
             for s in run if s.name == "agent.tool"}
    assert tools.keys() == {"search_company_documents", "get_financial_fact"}
    for a in tools.values():
        ids = list(a.get("fdi.evidence_ids") or [])  # type: ignore[call-overload]
        assert len(ids) == min(int(a["fdi.evidence_count"]), 50)  # type: ignore[call-overload]
        assert set(a.get("fdi.doc_ids") or []) <= {acme.doc_2026, acme.doc_2025}  # type: ignore[call-overload]
        assert int(a["fdi.result_chars"]) > 0 and a["fdi.result_truncated"] is False  # type: ignore[call-overload]
        assert (a["fdi.approval"], a["fdi.outside_scope"]) == ("none", False)
    fact = tools["get_financial_fact"]
    assert acme.fact("RFOGRS") in list(fact["fdi.evidence_ids"])  # type: ignore[call-overload]
    assert list(fact["fdi.doc_ids"]) == [acme.doc_2026]  # type: ignore[call-overload]
    (retrieval, *_) = [dict(s.attributes or {}) for s in run if s.name == "service.retrieval"]
    assert list(retrieval["fdi.retrieval.path"])  # type: ignore[call-overload]
    pages = list(retrieval.get("fdi.top_pages") or [])  # type: ignore[call-overload]
    assert len(pages) <= 10 and all(":" in p for p in pages)


# --------------------------------------------------------------------------
# O3 (#104): the Langfuse exporter
# --------------------------------------------------------------------------


def _with_langfuse(processor) -> InMemorySpanExporter:  # type: ignore[no-untyped-def]
    exporter = InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", sample_ratio=1.0, exporter=exporter,
                              content=True, langfuse=processor)
    return exporter


async def test_langfuse_down_run_completes(session_factory, make_runtime, user_id,
                                           acme) -> None:
    """Langfuse unreachable: the run completes as if it were not there, and
    every span meant for it is counted as dropped (D9)."""
    import socket
    import time

    from fdi.observability.langfuse import LangfuseConfig, otlp_processor

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    processor = otlp_processor(LangfuseConfig(host=f"http://127.0.0.1:{port}",
                                              public_key="pk", secret_key="sk"))
    spans = _with_langfuse(processor)
    try:
        started = time.monotonic()
        run = await _scripted_research_run(session_factory, make_runtime, user_id, acme, spans)
        elapsed = time.monotonic() - started
        processor.force_flush(60_000)
    finally:
        tracing.reset_tracing()
    assert any(s.name == "agent.run" for s in run)
    assert elapsed < 60  # export never sits on the run's path
    assert processor.stats.exported == 0
    assert processor.stats.dropped >= len([s for s in run if s.name in (
        "agent.run", "model.call", "agent.tool")])


@pytest.mark.skipif(not __import__("os").environ.get("LANGFUSE_TEST_HOST"),
                    reason="live Langfuse check: set LANGFUSE_TEST_HOST/_PUBLIC_KEY/"
                           "_SECRET_KEY to a running fdi-obs stack")
async def test_live_langfuse_receives_one_connected_trace(session_factory, make_runtime,
                                                          user_id, acme) -> None:
    """Against a RUNNING fdi-obs stack (opt-in): one scripted supervisor run
    is one Langfuse trace, sessioned and attributed, with nested agent,
    chain, generation, tool and retriever observations."""
    import asyncio
    import os

    import httpx

    from fdi.observability.langfuse import LangfuseConfig, otlp_processor

    config = LangfuseConfig(host=os.environ["LANGFUSE_TEST_HOST"],
                            public_key=os.environ["LANGFUSE_TEST_PUBLIC_KEY"],
                            secret_key=os.environ["LANGFUSE_TEST_SECRET_KEY"])
    processor = otlp_processor(config)
    spans = _with_langfuse(processor)
    try:
        run = await _scripted_research_run(session_factory, make_runtime, user_id, acme, spans)
        assert processor.force_flush(60_000)
    finally:
        tracing.reset_tracing()
    assert processor.stats.dropped == 0, processor.stats
    root = next(s for s in run if s.name == "agent.run")
    trace_id = f"{root.context.trace_id:032x}"
    expected = len([s for s in run if s.name in (
        "agent.run", "agent.node", "agent.specialist", "agent.tool", "model.call",
        "service.retrieval", "verify.figures", "answer.policy")])
    async with httpx.AsyncClient(base_url=config.host, timeout=10,
                                 auth=(config.public_key, config.secret_key)) as api:
        observations: list[dict[str, object]] = []
        for _ in range(40):  # ingestion is asynchronous
            observations = (await api.get("/api/public/v2/observations", params={
                "traceId": trace_id, "fields": "core,basic,model,usage,io",
                "limit": 100})).json()["data"]
            if len(observations) >= expected:
                break
            await asyncio.sleep(3)
    types = {str(o["type"]) for o in observations}
    assert {"AGENT", "CHAIN", "GENERATION", "TOOL", "RETRIEVER"} <= types, types
    roots = [o for o in observations if o.get("parentObservationId") is None]
    assert [r["name"] for r in roots] == ["agent.run"]
    ids = {o["id"] for o in observations}
    assert all(o["parentObservationId"] in ids for o in observations if o not in roots)
    assert {o.get("userId") for o in observations} == {user_id}
    gens = [o for o in observations if o["type"] == "GENERATION"]
    assert all(o.get("model") and o.get("input") and o.get("usageDetails") for o in gens)
