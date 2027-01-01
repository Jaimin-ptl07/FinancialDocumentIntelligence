"""The agent system's failure matrix (design §13.4) as fault-injection
scenarios of the shared harness (tests/harness, #15 / S10).

One scenario per row: the fault is real (a reset TCP connection to
Postgres, a refused MinIO / Milvus connection, Azure-shaped model errors
under the production model-call policy, a worker killed mid-step), and each
asserts what an Invitee and an operator observe -- run status, published
content, events -- with the recovery time recorded. None publishes an
unverified finding; none executes anything twice.

    pytest tests/integration/agents/runtime/test_failure_matrix.py -m harness \\
        --harness-report eval-runs/failure-matrix.json
    python scripts/failure_matrix.py eval-runs/failure-matrix.json
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import text

from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.modules.agents.domain.responses import AgentResponse, ToolCall
from fdi.modules.agents.domain.runtime import Budget, WriteClass
from fdi.modules.agents.infrastructure.checkpointer import open_checkpointer
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.agents.runtime.specs import RuntimeDeps
from fdi.modules.agents.runtime.toolbox import Tool, ToolBox, retrieval_toolbox
from fdi.modules.research.graphs import AskGraph
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.modules.retrieval.ports.embeddings import FakeEmbeddingClient
from fdi.workers.composition import ALL_PROMPTS
from tests.harness.faults import (
    DownVectorStore,
    FlakyModel,
    TcpProxy,
    rate_limited,
    server_error,
    timed_out,
    unreachable_store,
)
from tests.integration.agents.runtime.conftest import (
    BIG_BUDGET,
    RecordingAgent,
    dispatch_version,
    event_types,
    make_stale,
    run_row,
    submit_run,
)
from tests.integration.agents.runtime.supervisor_support import (
    Acme,
    RoleAgent,
    call,
    reply,
    seed_acme,
)
from tests.integration.agents.runtime.supervisor_support import (
    text as say,
)

pytestmark = [pytest.mark.integration, pytest.mark.harness]


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


async def _submit(session_factory, user_id: str, question: str,  # type: ignore[no-untyped-def]
                  budget: Budget = BIG_BUDGET) -> str:
    async with session_factory() as s:
        submitted = await AgentRunService.submit(
            s, SupervisorGraph(), user_id=user_id, request=question, params={},
            base_budget=budget, correlation_id=str(uuid.uuid4()))
        await s.commit()
    return submitted.run_id


def _supervisor(make_runtime, model, **kw):  # type: ignore[no-untyped-def]
    return make_runtime(model, graphs={SUPERVISOR_GRAPH: SupervisorGraph()}, **kw)


def _revenue(acme: Acme, value: str = "2,67,021") -> dict[str, object]:
    return {"text": f"Revenue from operations was ₹{value} crore in FY2025-26",
            "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": value,
            "unit": "crore"}


def _lookup(acme: Acme, *research: object) -> dict[str, list[object]]:
    return {
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                     reply({"claims": [_revenue(acme)]}), *research],
        "synthesize": [say("Revenue was ₹2,67,021 crore [1].")],
    }


async def _invocations(session_factory, run_id: str) -> list[tuple[str, str]]:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        rows = await AgentRunRepository(s).invocations(run_id)
    return [(r.tool, r.tool_call_id) for r in rows]


# --------------------------------------------------------------------------
# Model calls
# --------------------------------------------------------------------------


async def test_llm_429_and_timeouts_are_retried_and_the_run_carries_on(
    scenario, session_factory, make_runtime, user_id, acme
) -> None:
    scenario.row("llm_transient", fault="Azure 429 (Retry-After) and a timeout on model calls",
                 expected="bounded retry by the model-call policy; the run completes; the "
                          "ledger records every attempt")
    model = FlakyModel(RoleAgent(_lookup(acme)),
                       lambda i: {0: [rate_limited("1")], 1: [timed_out(), server_error()]}
                       .get(i, []))
    run_id = await _submit(session_factory, user_id, "ACME revenue FY2025-26?")
    assert await _supervisor(make_runtime, model).execute(run_id, 1) == "completed"
    run = await run_row(session_factory, run_id)
    assert run.result["claims"][0]["status"] == "verified"
    async with session_factory() as s:
        attempts = sorted((await s.execute(text(
            "SELECT attempts FROM llm_usage_event WHERE agent_run_id = :r"),
            {"r": run_id})).scalars())
    assert model.attempts == model.calls + 3
    scenario.note(f"{model.calls} model calls, {model.attempts} attempts")
    assert sorted(attempts)[-2:] == [2, 3]  # the retried calls are on the ledger


async def test_an_unrecoverable_model_fails_the_run_clearly_and_it_resumes(
    scenario, session_factory, make_runtime, user_id, acme
) -> None:
    scenario.row("llm_down", fault="every model call times out (Azure unreachable)",
                 expected="retries exhausted -> run failed with the reason; nothing "
                          "published; checkpoint kept; resumes once the model is back")
    down = {"on": True}
    model = FlakyModel(RoleAgent(_lookup(acme)),
                       lambda i: [timed_out()] * 4 if down["on"] else [], max_attempts=3)
    runtime = _supervisor(make_runtime, model)
    run_id = await _submit(session_factory, user_id, "ACME revenue FY2025-26?")
    with pytest.raises(Exception, match="model call failed"):
        await runtime.execute(run_id, 1)
    run = await run_row(session_factory, run_id)
    assert run.status == "failed" and "model call failed (timeout) after 3" in run.error
    assert run.result is None
    assert (await event_types(session_factory, run_id))[-1] == "run.failed"
    # #102: the call that returned nothing is on the ledger, as a failed row.
    async with session_factory() as s:
        failed = (await s.execute(text(
            "SELECT status, error_kind, attempts, input_tokens, output_tokens, operation,"
            " prompt_name FROM llm_usage_event WHERE agent_run_id = :r"),
            {"r": run_id})).all()
    assert [tuple(r) for r in failed] == [("failed", "timeout", 3, 0, 0, "understand",
                                            "understand")]

    down["on"] = False
    with scenario.recovering():
        async with session_factory() as s:
            await AgentRunService.resume(s, run_id, user_id)
            await s.commit()
        assert await runtime.execute(run_id, await dispatch_version(session_factory, run_id)) \
            == "completed"
    assert (await run_row(session_factory, run_id)).result["claims"][0]["status"] == "verified"


# --------------------------------------------------------------------------
# Retrieval and stores
# --------------------------------------------------------------------------


async def test_milvus_down_degrades_the_hybrid_path_and_structured_answers_still_verify(
    scenario, session_factory, make_runtime, user_id, acme
) -> None:
    scenario.row("milvus_down", fault="Milvus refuses every connection",
                 expected="hybrid retrieval reported degraded to the agent; the structured "
                          "(Financial fact) answer is verified; nothing claims Milvus results")
    seen: dict[str, object] = {}

    def look(messages):  # type: ignore[no-untyped-def]
        seen["search"] = str(next(m for m in reversed(messages)
                                  if m.get("role") == "tool")["content"])
        return call("get_financial_fact", call_id="c2", concept="RFOGRS",
                    fiscal_year="FY2025-26")

    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": [call("search_company_documents", query="revenue from operations"),
                     look, reply({"claims": [_revenue(acme)]})],
        "synthesize": [say("Revenue was ₹2,67,021 crore [1].")],
    })
    runtime = _supervisor(make_runtime, agent, embedder=FakeEmbeddingClient(),
                          vector_store=DownVectorStore())
    run_id = await _submit(session_factory, user_id, "ACME revenue FY2025-26?")
    assert await runtime.execute(run_id, 1) == "completed"
    assert '"degraded"' in str(seen["search"]) and "ConnectionRefusedError" in str(seen["search"])
    assert (await run_row(session_factory, run_id)).result["claims"][0]["status"] == "verified"


async def test_a_failing_retrieval_tool_fails_its_call_and_the_run_still_answers(
    scenario, session_factory, make_runtime, user_id, acme, monkeypatch
) -> None:
    scenario.row("retrieval_failure", fault="the retrieval service raises inside a tool",
                 expected="the call fails with its reason (no crash); the task carries on "
                          "with other tools and the run answers from what suffices")
    from fdi.modules.retrieval.services import unified as retrieval_service

    async def broken(self, request):  # type: ignore[no-untyped-def]
        raise ConnectionResetError("retrieval backend reset the connection")

    monkeypatch.setattr(retrieval_service.RetrievalService, "retrieve", broken)
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": [call("search_company_documents", query="revenue"),
                     call("get_financial_fact", call_id="c2", concept="RFOGRS",
                          fiscal_year="FY2025-26"),
                     reply({"claims": [_revenue(acme)]})],
        "synthesize": [say("Revenue was ₹2,67,021 crore [1].")],
    })
    run_id = await _submit(session_factory, user_id, "ACME revenue FY2025-26?")
    assert await _supervisor(make_runtime, agent).execute(run_id, 1) == "completed"
    async with session_factory() as s:
        rows = await AgentRunRepository(s).invocations(run_id)
    failed = [r for r in rows if r.tool == "search_company_documents"]
    assert failed[0].status == "failed" and "ConnectionResetError" in str(failed[0].error)
    assert (await run_row(session_factory, run_id)).result["claims"][0]["status"] == "verified"


async def test_minio_down_means_nothing_is_verified_without_its_evidence(
    scenario, session_factory, make_runtime, user_id, acme, _checkpoints
) -> None:
    scenario.row("minio_down", fault="MinIO refuses every connection",
                 expected="Evidence inspection degrades; a claim whose Evidence text "
                          "cannot be read is not verified; figures from Postgres still are")
    explanation = {"text": "Other income rose mainly on higher interest income from treasury "
                           "investments", "kind": "qualitative", "evidence_ids": [acme.note]}
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                     reply({"claims": [_revenue(acme), explanation]}),
                     reply({"claims": []}), reply({"claims": []})],
        "verify": [reply({"verdicts": [{"claim_id": "t1.2", "verdict": "supported",
                                        "rationale": "says so"}]})] * 3,
        "synthesize": [say("Revenue was ₹2,67,021 crore [1].")],
    })
    deps = RuntimeDeps(
        session_factory=session_factory, store=unreachable_store(),
        checkpointer=lambda: open_checkpointer(_checkpoints), agent_client=agent,
        prompts=ALL_PROMPTS, graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    run_id = await _submit(session_factory, user_id, "ACME revenue and why other income rose?")
    assert await AgentRunService(deps).execute(run_id, 1) == "completed"
    claims = {c["kind"]: c["status"] for c in
              (await run_row(session_factory, run_id)).result["claims"]}
    assert claims["figure"] == "verified"
    assert claims["qualitative"] != "verified"


@pytest.mark.usefixtures("stub_fdi_env")  # the sweep reads the lease of steps
async def test_postgres_down_mid_run_publishes_nothing_and_the_run_resumes(
    scenario, session_factory, store, user_id, acme, postgres_url
) -> None:
    scenario.row("postgres_down", fault="every Postgres connection reset mid-run, new ones "
                                        "refused (TCP proxy cut)",
                 expected="the run stops; nothing is published (no result, no answer); "
                          "once Postgres is back the stale-lease sweep resumes it from its "
                          "checkpoint and it completes, tool calls not repeated")
    url = urlsplit(postgres_url)
    proxy = await TcpProxy(url.hostname or "localhost", url.port or 5432).start()
    proxied = urlunsplit(url._replace(netloc=f"{url.username}:{url.password}@127.0.0.1:"
                                             f"{proxy.port}"))
    engine = make_engine(proxied)
    cut = {"done": False}

    class CutAtSynthesis(RoleAgent):
        def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
            if self._role(messages) == "synthesize" and not cut["done"]:
                cut["done"] = True
                proxy.down_from_thread()  # Postgres "goes down" while the model thinks
            return super().complete(messages, tools, meta=meta, require_tool=require_tool)

    agent = CutAtSynthesis({**_lookup(acme), "synthesize": [say("Revenue was ₹2,67,021 "
                                                                "crore [1].")] * 2})
    deps = RuntimeDeps(
        session_factory=make_session_factory(engine), store=store,
        checkpointer=lambda: open_checkpointer(proxied),
        agent_client=agent, prompts=ALL_PROMPTS, graphs={SUPERVISOR_GRAPH: SupervisorGraph()},
        lease_seconds=30)
    try:
        run_id = await _submit(session_factory, user_id, "ACME revenue FY2025-26?")
        before = await _invocations(session_factory, run_id)
        try:
            outcome = await AgentRunService(deps).execute(run_id, 1)
        except Exception as exc:  # noqa: BLE001 -- whatever the driver raises on a reset
            outcome = f"raised {type(exc).__name__}"
        scenario.note(f"delivery during the outage: {outcome}")
        assert cut["done"]
        assert outcome != "completed"
        run = await run_row(session_factory, run_id)
        assert run.status == "running" and run.result is None  # nothing published
        made = await _invocations(session_factory, run_id)
        assert made and made != before

        await proxy.up()
        with scenario.recovering():
            await make_stale(session_factory, run_id)
            import fdi.workers.composition  # noqa: F401 -- registers the sweepers
            from fdi.modules.jobs import sweep_stale

            await sweep_stale(session_factory, lease_seconds=30)
            version = await dispatch_version(session_factory, run_id)
            assert await AgentRunService(deps).execute(run_id, version) == "completed"
        run = await run_row(session_factory, run_id)
        assert run.result["claims"][0]["status"] == "verified"
        assert await _invocations(session_factory, run_id) == made  # not repeated
    finally:
        await engine.dispose()
        await proxy.close()


# --------------------------------------------------------------------------
# The runtime
# --------------------------------------------------------------------------


class WorkerLost(BaseException):
    """A worker process dying (SIGKILL): nothing in the runtime handles it."""


def _counting(name: str, counts: dict[str, int], *, crash_once: bool = False,
              write_class: WriteClass = WriteClass.READ_ONLY) -> Tool:
    async def run(arguments: Mapping[str, object], ctx: object) -> dict[str, object]:
        counts[name] = counts.get(name, 0) + 1
        if crash_once and counts[name] == 1:
            raise WorkerLost(name)
        if arguments.get("raise"):
            raise RuntimeError("node exception")
        return {"tool": name, "n": counts[name]}

    return Tool(name=name, schema={"type": "function", "function": {"name": name,
                                                                     "parameters": {}}},
                write_class=write_class, call=run, validate=lambda a: dict(a))


async def test_a_worker_crash_resumes_from_its_checkpoint_without_repeating_calls(
    scenario, session_factory, make_runtime, user_id
) -> None:
    scenario.row("worker_crash", fault="the worker dies mid-step (lease held, no cleanup)",
                 expected="redelivery after the lease goes stale resumes from the last "
                          "checkpoint; completed tool calls are not repeated")
    counts: dict[str, int] = {}
    graph = AskGraph(ToolBox([_counting("alpha", counts),
                              _counting("boom", counts, crash_once=True)]))
    agent = RecordingAgent([
        AgentResponse(tool_calls=[ToolCall(id="a", name="alpha", arguments={}),
                                  ToolCall(id="b", name="boom", arguments={})]),
        AgentResponse(content="done")])
    service = make_runtime(agent, graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "q", spec=graph)
    with pytest.raises(WorkerLost):
        await service.execute(run_id, 1)
    with scenario.recovering():
        await make_stale(session_factory, run_id)
        assert await service.execute(run_id, 1) == "completed"
    assert counts == {"alpha": 1, "boom": 2}
    assert "run.resumed" in await event_types(session_factory, run_id)


async def test_a_node_exception_is_recorded_and_the_run_resumes(
    scenario, session_factory, make_runtime, user_id
) -> None:
    scenario.row("node_exception", fault="an unexpected exception inside a graph node",
                 expected="run failed with the error; checkpoint kept; the Invitee's "
                          "resume completes it without repeating earlier calls")
    counts: dict[str, int] = {}
    graph = AskGraph(ToolBox([_counting("alpha", counts)]))

    class ExplodesOnce(RecordingAgent):
        exploded = False

        def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
            if len(self.calls) == 1 and not ExplodesOnce.exploded:
                ExplodesOnce.exploded = True
                raise KeyError("a bug in a node")
            return super().complete(messages, tools, meta=meta, require_tool=require_tool)

    agent = ExplodesOnce([
        AgentResponse(tool_calls=[ToolCall(id="a", name="alpha", arguments={})]),
        AgentResponse(content="done")])
    service = make_runtime(agent, graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "q", spec=graph)
    with pytest.raises(KeyError):
        await service.execute(run_id, 1)
    run = await run_row(session_factory, run_id)
    assert run.status == "failed" and "KeyError" in run.error and run.result is None
    with scenario.recovering():
        async with session_factory() as s:
            await AgentRunService.resume(s, run_id, user_id)
            await s.commit()
        assert await service.execute(run_id, 2) == "completed"
    assert counts == {"alpha": 1}


async def test_a_duplicate_delivery_executes_once(scenario, session_factory, make_runtime,
                                                  user_id) -> None:
    scenario.row("duplicate_delivery", fault="the same message delivered twice, concurrently",
                 expected="exactly one execution; the other delivery does nothing")
    counts: dict[str, int] = {}
    graph = AskGraph(ToolBox([_counting("alpha", counts)]))
    agent = RecordingAgent([
        AgentResponse(tool_calls=[ToolCall(id="a", name="alpha", arguments={})]),
        AgentResponse(content="done")])
    service = make_runtime(agent, graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "q", spec=graph)
    outcomes = await asyncio.gather(service.execute(run_id, 1), service.execute(run_id, 1))
    assert sorted(outcomes)[0] == "completed" and "completed" in outcomes
    assert outcomes.count("completed") == 1
    assert counts == {"alpha": 1} and len(agent.calls) == 2


# --------------------------------------------------------------------------
# What the run decides
# --------------------------------------------------------------------------


async def test_insufficient_evidence_answers_inconclusively_never_with_a_guess(
    scenario, session_factory, make_runtime, user_id, acme
) -> None:
    scenario.row("insufficient_evidence", fault="research finds nothing that answers",
                 expected="an inconclusive answer that says so; no verified claim; no "
                          "figure stated")
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": [reply({"claims": []})] * 3,
        "synthesize": [say("Revenue was probably ₹3,00,000 crore.")] * 2,
    })
    run_id = await _submit(session_factory, user_id, "ACME brand value FY2025-26?")
    assert await _supervisor(make_runtime, agent).execute(run_id, 1) in (
        "completed", "completed_partial")
    result = (await run_row(session_factory, run_id)).result
    assert result["claims"] == [] or all(c["status"] != "verified" for c in result["claims"])
    assert "3,00,000" not in result["answer"]


async def test_a_runaway_loop_is_stopped_by_the_budget(scenario, session_factory, make_runtime,
                                                       user_id, acme) -> None:
    scenario.row("runaway_loop", fault="the model calls tools forever",
                 expected="the runtime's budget stops it: completed_partial with the "
                          "reason, never an unbounded run")
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name]})],
        "research": [call("search_company_documents", call_id=f"c{i}", query="revenue")
                     for i in range(40)],
        "synthesize": [say("No verified figure.")] * 2,
    })
    budget = Budget(max_steps=12, max_tool_calls_per_task=3, max_tokens=300_000)
    run_id = await _submit(session_factory, user_id, "ACME revenue?", budget=budget)
    outcome = await _supervisor(make_runtime, agent).execute(run_id, 1)
    run = await run_row(session_factory, run_id)
    # O5 (#106): the budget cut the research short, so the run says so --
    # completed_partial with the reason, and the budget_truncated score --
    # instead of reporting `completed` with stop None.
    assert outcome == "completed_partial"
    assert run.stop_reason == "max_tool_calls"
    assert run.result["quality"]["budget_truncated"] == 1.0
    async with session_factory() as s:
        made = len(await AgentRunRepository(s).invocations(run_id))
        events = await AgentRunRepository(s).events(run_id)
    assert made <= 3 * 2  # one task (plus one sufficiency round) at most
    assert any(e.type == "task.completed" and (e.payload or {}).get("truncated")
               for e in events)
    scenario.note(f"outcome {outcome}, stop {run.stop_reason}, {made} tool calls, "
                  f"budget_truncated {run.result['quality']['budget_truncated']}")


def _approval_graph(deleted: list[str]) -> AskGraph:
    async def delete(arguments: Mapping[str, object], ctx: object) -> dict[str, object]:
        deleted.append(str(arguments.get("target")))
        return {"deleted": arguments.get("target")}

    tool = Tool(name="delete_report", schema={"type": "function",
                                              "function": {"name": "delete_report"}},
                write_class=WriteClass.CONSEQUENTIAL_WRITE, call=delete,
                validate=lambda a: dict(a))
    return AskGraph(retrieval_toolbox().with_tools(tool))


async def test_a_pending_approval_survives_worker_restarts(scenario, session_factory,
                                                           make_runtime, user_id) -> None:
    scenario.row("approval_pending", fault="workers restart while an Approval is pending",
                 expected="the run stays paused across restarts and redeliveries; nothing "
                          "is written until the Invitee approves; then it runs once")
    deleted: list[str] = []
    script = [AgentResponse(tool_calls=[ToolCall(id="d1", name="delete_report",
                                                 arguments={"target": "r7"})]),
              AgentResponse(content="Deleted r7.")]
    graph = _approval_graph(deleted)
    run_id = await submit_run(session_factory, user_id, "delete r7", spec=graph)
    assert await make_runtime(RecordingAgent(script[:1]), graphs={"ask": graph}) \
        .execute(run_id, 1) == "awaiting_approval"
    for _ in range(2):  # two "restarts": fresh runtimes, old message redelivered
        fresh = make_runtime(RecordingAgent([]), graphs={"ask": graph})
        assert await fresh.execute(run_id, 1) == "awaiting_approval"
        await make_stale(session_factory, run_id)
    assert deleted == []
    async with session_factory() as s:
        approval = (await AgentRunRepository(s).approvals(run_id))[0]
        await AgentRunService.decide_approval(s, run_id, approval.id, user_id=user_id,
                                              approve=True)
        await s.commit()
    with scenario.recovering():
        assert await make_runtime(RecordingAgent(script[1:]), graphs={"ask": graph}) \
            .execute(run_id, 2) == "completed"
    assert deleted == ["r7"]


async def test_after_a_cancel_nothing_is_written(scenario, session_factory, make_runtime,
                                                 user_id) -> None:
    scenario.row("cancel", fault="the Invitee cancels while the model is mid-call",
                 expected="the run ends cancelled; no tool call and no write after the cancel")
    loop = asyncio.get_running_loop()
    made: list[str] = []
    counts: dict[str, int] = {}
    tool = _counting("write_note", counts, write_class=WriteClass.CONTROLLED_WRITE)
    graph = AskGraph(ToolBox([tool]))
    run_ids: list[str] = []

    class CancelWhileThinking(RecordingAgent):
        def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
            async def cancel() -> None:
                async with session_factory() as s:
                    await AgentRunService.cancel(s, run_ids[0], user_id)
                    await s.commit()
            asyncio.run_coroutine_threadsafe(cancel(), loop).result(timeout=30)
            return super().complete(messages, tools, meta=meta, require_tool=require_tool)

    agent = CancelWhileThinking([AgentResponse(tool_calls=[
        ToolCall(id="w", name="write_note", arguments={})])])
    run_ids.append(await submit_run(session_factory, user_id, "q", spec=graph))
    assert await make_runtime(agent, graphs={"ask": graph}).execute(run_ids[0], 1) \
        == "cancelled"
    assert counts == {} and made == []
    types = await event_types(session_factory, run_ids[0])
    assert not any(t.startswith("tool.") for t in types[types.index("run.cancel_requested"):])
