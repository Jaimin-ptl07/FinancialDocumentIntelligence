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

from fdi.pipeline.agent_runs import AgentRunService
from fdi.pipeline.supervisor import SUPERVISOR_GRAPH, SupervisorGraph
from fdi.platform.obs import tracing
from tests.integration.agent_runtime.conftest import BIG_BUDGET
from tests.integration.agent_runtime.hardening_support import FlakyModel, rate_limited
from tests.integration.agent_runtime.supervisor_support import (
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
