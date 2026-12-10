"""Run-quality scores on real supervisor runs (LLM observability O5, #106):
each misbehaviour the scores exist for -- a research task that called no
tool, findings that came back as prose -- shows up on
`agent_run.result["quality"]` and is pushed to the run's trace; a Langfuse
that cannot be reached changes nothing about the run."""

import socket
import time
import uuid
from collections.abc import Iterator, Sequence

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fdi.modules.agents.infrastructure.langfuse_api import score_sink
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.llmops.domain.run_quality import Score
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.observability import tracing
from fdi.observability.langfuse import LangfuseConfig
from tests.integration.agents.runtime.conftest import BIG_BUDGET, run_row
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
    tracing.configure_tracing(service="test", sample_ratio=1.0, exporter=exporter)
    yield exporter
    tracing.reset_tracing()


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


def _claim(acme: Acme) -> dict[str, object]:
    return {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
            "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
            "unit": "crore"}


class Captured:
    """A score sink that keeps what it was given."""

    def __init__(self) -> None:
        self.pushed: list[tuple[str, list[Score]]] = []

    def __call__(self, trace_id: str, scores: Sequence[Score]) -> None:
        self.pushed.append((trace_id, list(scores)))


async def _run(session_factory, make_runtime, user_id, acme: Acme,  # type: ignore[no-untyped-def]
               research: list[object], *, sink: object = None) -> tuple[str, str]:
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": research,  # type: ignore[dict-item]
        "synthesize": [text("Revenue was ₹2,67,021 crore [1].")] * 2,
    })
    async with session_factory() as s:
        submitted = await AgentRunService.submit(
            s, SupervisorGraph(), user_id=user_id, request="ACME revenue FY2025-26?",
            params={}, base_budget=BIG_BUDGET, correlation_id=str(uuid.uuid4()))
        await s.commit()
    runtime = make_runtime(agent, graphs={SUPERVISOR_GRAPH: SupervisorGraph()},
                           score_sink=sink)
    return submitted.run_id, await runtime.execute(submitted.run_id, 1)


async def test_a_research_task_without_a_tool_call_scores_zero_tool_tasks(
        session_factory, make_runtime, user_id, acme, spans) -> None:
    sink = Captured()
    run_id, outcome = await _run(session_factory, make_runtime, user_id, acme,
                                 [reply({"claims": [_claim(acme)]})], sink=sink)
    assert outcome == "completed"
    quality = (await run_row(session_factory, run_id)).result["quality"]
    assert quality["zero_tool_tasks"] == 1.0
    assert quality["json_dropped"] == 0.0 and quality["budget_truncated"] == 0.0
    assert quality["outcome_kind"] == "answer" and quality["stop_reason"] == "none"
    assert quality["claims_total"] == 1.0
    # Pushed once, to the run's own trace -- the one its ledger rows carry.
    ((trace_id, pushed),) = sink.pushed
    (run_span,) = [s for s in spans.get_finished_spans() if s.name == "agent.run"]
    assert trace_id == f"{run_span.context.trace_id:032x}"
    assert {s.name: s.value for s in pushed} == quality


async def test_findings_that_are_prose_score_json_dropped(session_factory, make_runtime,
                                                          user_id, acme, spans) -> None:
    run_id, outcome = await _run(session_factory, make_runtime, user_id, acme, [
        call("search_company_documents", query="revenue"),
        text("Revenue grew strongly this year."),  # prose: the findings are dropped
        # The sufficiency round (no claims came back) researches again, properly.
        call("search_company_documents", call_id="c2", query="revenue from operations"),
        reply({"claims": [_claim(acme)]}),
    ])
    assert outcome == "completed"
    quality = (await run_row(session_factory, run_id)).result["quality"]
    assert quality["json_dropped"] == 1.0
    assert quality["zero_tool_tasks"] == 0.0
    assert quality["verified_ratio"] == 1.0


async def test_langfuse_unreachable_changes_nothing_about_the_run(
        session_factory, make_runtime, user_id, acme, spans) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    dead = score_sink(LangfuseConfig(host=f"http://127.0.0.1:{port}", public_key="pk",
                                     secret_key="sk"))
    research = [call("search_company_documents", query="revenue"),
                reply({"claims": [_claim(acme)]})]
    started = time.monotonic()
    run_id, outcome = await _run(session_factory, make_runtime, user_id, acme,
                                 list(research), sink=dead)
    elapsed = time.monotonic() - started
    assert outcome == "completed"
    run = await run_row(session_factory, run_id)
    assert run.status == "completed" and run.result["quality"]["zero_tool_tasks"] == 0.0
    assert elapsed < 30  # a refused connection fails at once; 3 s timeout at worst
