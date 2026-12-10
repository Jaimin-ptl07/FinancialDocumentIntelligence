"""Agent runs survive what at-least-once delivery and lost workers do (S6).

* a worker killed mid-step: the run resumes from its last checkpoint, and
  tool calls already made are not made again;
* a graph with parallel branches resumes without re-running a branch that
  finished and without losing one that did not;
* a duplicate delivery executes nothing;
* a failed run resumes from its checkpoint;
* a transient model error is retried within the budget;
* graph state stays small: tool results live on the audit, not in state;
* finished runs' checkpoints are purged after retention.
"""

import operator
from collections.abc import Mapping, Sequence
from typing import Annotated, TypedDict

import openai
import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from sqlalchemy import text

from fdi.modules.agents.domain.responses import AgentResponse, ToolCall
from fdi.modules.agents.domain.runtime import Budget, RunStatus, WriteClass
from fdi.modules.agents.infrastructure.checkpointer import delete_threads, open_checkpointer
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.execution import RunContext
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.agents.runtime.specs import RunOutcome
from fdi.modules.agents.runtime.toolbox import Tool, ToolBox
from fdi.modules.research.graphs import AskGraph
from tests.integration.agents.runtime.conftest import (
    RecordingAgent,
    dispatch_version,
    event_types,
    make_stale,
    run_row,
    submit_run,
)

pytestmark = pytest.mark.integration


class WorkerLost(BaseException):
    """Stands in for the worker process dying: a BaseException, so nothing
    in the runtime handles it -- the run is left exactly as a SIGKILL would
    leave it (running, lease held, last checkpoint on disk)."""


def _counting_tool(name: str, counts: dict[str, int], *, crash_once: bool = False,
                   write_class: WriteClass = WriteClass.READ_ONLY) -> Tool:
    async def call(arguments: Mapping[str, object], ctx: object) -> dict[str, object]:
        counts[name] = counts.get(name, 0) + 1
        if crash_once and counts[name] == 1:
            raise WorkerLost(name)
        return {"tool": name, "n": counts[name]}

    return Tool(name=name, schema={"type": "function", "function": {"name": name,
                                                                     "parameters": {}}},
                write_class=write_class, call=call, validate=lambda a: dict(a))


async def test_a_run_killed_mid_step_resumes_without_repeating_tool_calls(
    session_factory, make_runtime, user_id
) -> None:
    counts: dict[str, int] = {}
    graph = AskGraph(ToolBox([_counting_tool("alpha", counts),
                              _counting_tool("boom", counts, crash_once=True)]))
    agent = RecordingAgent([
        AgentResponse(tool_calls=[ToolCall(id="a", name="alpha", arguments={}),
                                  ToolCall(id="b", name="boom", arguments={})]),
        AgentResponse(content="done"),
    ])
    service = make_runtime(agent, graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "q", spec=graph)

    with pytest.raises(WorkerLost):
        await service.execute(run_id, 1)
    run = await run_row(session_factory, run_id)
    assert run.status == "running" and run.lease_token is not None  # what a dead worker leaves

    # Redelivered while the lease is fresh: someone (apparently) holds it.
    assert await service.execute(run_id, 1) == "held"
    await make_stale(session_factory, run_id)
    assert await service.execute(run_id, 1) == "completed"

    assert counts == {"alpha": 1, "boom": 2}  # alpha NOT repeated; boom finished
    assert len(agent.calls) == 2  # the checkpointed model step was not repeated
    run = await run_row(session_factory, run_id)
    assert (run.status, run.tool_calls) == ("completed", 2)
    types = await event_types(session_factory, run_id)
    assert "run.resumed" in types and types[-1] == "run.completed"


# --- a graph with parallel branches -------------------------------------


class FanState(TypedDict, total=False):
    items: list[str]
    done: Annotated[list[str], operator.add]


class FanOutGraph:
    """Three parallel branches (LangGraph `Send`); branch "2" fails on its
    first attempt. Proves resume over the node shape S7's supervisor uses."""

    name = "fanout"

    def __init__(self, ran: list[str], *, fail: type[BaseException]) -> None:
        self.ran = ran
        self.fail = fail
        self.failed = False

    def budget(self, base: Budget, params: Mapping[str, object]) -> Budget:
        return base

    def tasks(self, request: str) -> Sequence[tuple[str, str]]:
        return [("fanout", "three branches")]

    def initial_state(self, run: AgentRunRow) -> dict[str, object]:
        return {"items": ["1", "2", "3"], "done": []}

    def build(self, ctx: RunContext) -> StateGraph:  # type: ignore[type-arg]
        async def work(arg: dict[str, str]) -> dict[str, object]:
            self.ran.append(arg["i"])
            if arg["i"] == "2" and not self.failed:
                self.failed = True
                raise self.fail("branch 2")
            return {"done": [arg["i"]]}

        g: StateGraph = StateGraph(FanState)  # type: ignore[type-arg]
        g.add_node("work", work)
        g.add_conditional_edges(START, lambda s: [Send("work", {"i": i}) for i in s["items"]])
        g.add_edge("work", END)
        return g

    async def outcome(self, ctx: RunContext, final: Mapping[str, object]) -> RunOutcome:
        done = final.get("done")
        return RunOutcome(status=RunStatus.COMPLETED,
                          result={"done": sorted(done) if isinstance(done, list) else []})


@pytest.mark.parametrize("fail", [WorkerLost, RuntimeError])
async def test_parallel_branches_resume_without_rerunning_finished_ones(
    session_factory, make_runtime, user_id, fail
) -> None:
    ran: list[str] = []
    spec = FanOutGraph(ran, fail=fail)
    service = make_runtime(None, graphs={"fanout": spec})
    run_id = await submit_run(session_factory, user_id, "fan out", spec=spec)

    if fail is WorkerLost:
        with pytest.raises(WorkerLost):
            await service.execute(run_id, 1)
        await make_stale(session_factory, run_id)
        version = 1
    else:
        with pytest.raises(RuntimeError):
            await service.execute(run_id, 1)
        assert (await run_row(session_factory, run_id)).status == "failed"
        # A failed run with a checkpoint can be resumed by its Invitee.
        await _mark_stepped(session_factory, run_id)
        async with session_factory() as s:
            _, _outbox = await AgentRunService.resume(s, run_id, user_id)
            await s.commit()
        version = await dispatch_version(session_factory, run_id)
        assert version == 2

    assert await service.execute(run_id, version) == "completed"
    assert sorted(ran) == ["1", "2", "2", "3"]  # 1 and 3 once; 2 retried once
    run = await run_row(session_factory, run_id)
    result = dict(run.result)
    result.pop("quality")  # O5: the run's quality scores, beside its result
    assert result == {"done": ["1", "2", "3"]}  # nothing lost


async def _mark_stepped(session_factory, run_id: str) -> None:
    # The fan-out spec makes no model step; resume needs one on record.
    async with session_factory() as s:
        await s.execute(text("UPDATE agent_run SET steps = 1 WHERE id = :id"), {"id": run_id})
        await s.commit()


async def test_a_duplicate_delivery_executes_nothing(session_factory, make_runtime, user_id
                                                     ) -> None:
    agent = RecordingAgent([AgentResponse(content="answer")])
    service = make_runtime(agent)
    run_id = await submit_run(session_factory, user_id, "q")
    assert await service.execute(run_id, 1) == "completed"
    assert await service.execute(run_id, 1) == "finished"
    assert await service.execute(run_id, 7) == "finished"
    assert len(agent.calls) == 1


async def test_two_concurrent_deliveries_run_the_run_once(session_factory, make_runtime,
                                                          user_id) -> None:
    import asyncio

    agent = RecordingAgent([AgentResponse(content="answer")])
    service = make_runtime(agent)
    run_id = await submit_run(session_factory, user_id, "q")
    outcomes = sorted(await asyncio.gather(service.execute(run_id, 1),
                                           service.execute(run_id, 1)))
    assert outcomes in (["completed", "held"], ["completed", "finished"])
    assert len(agent.calls) == 1


async def test_a_failed_run_resumes_from_its_checkpoint(session_factory, make_runtime,
                                                        user_id) -> None:
    counts: dict[str, int] = {}
    graph = AskGraph(ToolBox([_counting_tool("alpha", counts)]))

    class Flaky(RecordingAgent):
        def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
            if len(self.calls) == 1 and not getattr(self, "failed", False):
                self.failed = True
                raise ValueError("model returned garbage")  # not transient
            return super().complete(messages, tools, meta=meta, require_tool=require_tool)

    agent = Flaky([AgentResponse(tool_calls=[ToolCall(id="a", name="alpha", arguments={})]),
                   AgentResponse(content="the answer")])
    service = make_runtime(agent, graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "q", spec=graph)
    with pytest.raises(ValueError):
        await service.execute(run_id, 1)
    run = await run_row(session_factory, run_id)
    assert run.status == "failed" and "ValueError" in run.error

    async with session_factory() as s:
        await AgentRunService.resume(s, run_id, user_id)
        await s.commit()
    assert await service.execute(run_id, 2) == "completed"
    assert counts == {"alpha": 1}
    assert (await run_row(session_factory, run_id)).result["answer"] == "the answer"


async def test_a_transient_model_error_is_retried_within_the_budget(
    session_factory, make_runtime, user_id
) -> None:
    import httpx

    class Blip(RecordingAgent):
        def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
            if not getattr(self, "blipped", False):
                self.blipped = True
                raise openai.APITimeoutError(request=httpx.Request("POST", "https://x"))
            return super().complete(messages, tools, meta=meta, require_tool=require_tool)

    service = make_runtime(Blip([AgentResponse(content="ok")]))
    run_id = await submit_run(session_factory, user_id, "q")
    assert await service.execute(run_id, 1) == "completed"


async def test_graph_state_carries_calls_not_tool_results(session_factory, make_runtime,
                                                          user_id, _checkpoints) -> None:
    counts: dict[str, int] = {}
    big = "x" * 200_000

    async def large(arguments: Mapping[str, object], ctx: object) -> dict[str, object]:
        counts["large"] = 1
        return {"blob": big}

    tool = Tool(name="large", schema={"type": "function", "function": {"name": "large"}},
                write_class=WriteClass.READ_ONLY, call=large, validate=lambda a: dict(a))
    graph = AskGraph(ToolBox([tool]))
    agent = RecordingAgent([AgentResponse(tool_calls=[ToolCall(id="a", name="large",
                                                               arguments={})]),
                            AgentResponse(content="done")])
    service = make_runtime(agent, graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "q", spec=graph)
    assert await service.execute(run_id, 1) == "completed"

    async with open_checkpointer(_checkpoints) as saver:
        latest = await saver.aget_tuple({"configurable": {"thread_id": run_id}})
    assert latest is not None
    assert big not in repr(latest.checkpoint)
    # ...but the model still saw it (bounded), read back from the audit.
    assert "[TRUNCATED" in str(agent.seen[1][-1]["content"])


async def test_finished_runs_checkpoints_are_purged_after_retention(
    session_factory, make_runtime, user_id, _checkpoints
) -> None:
    service = make_runtime(RecordingAgent([AgentResponse(content="ok")]))
    run_id = await submit_run(session_factory, user_id, "q")
    await service.execute(run_id, 1)
    async with session_factory() as s:
        await s.execute(text("UPDATE agent_run SET finished_at = now() - interval '30 days' "
                             "WHERE id = :id"), {"id": run_id})
        await s.commit()
        due = await AgentRunRepository(s).purgeable(older_than_days=14, limit=10_000)
    assert run_id in due
    await delete_threads(_checkpoints, [run_id])
    async with session_factory() as s:
        await AgentRunRepository(s).mark_purged([run_id])
        await s.commit()
    async with open_checkpointer(_checkpoints) as saver:
        assert await saver.aget_tuple({"configurable": {"thread_id": run_id}}) is None
    run = await run_row(session_factory, run_id)
    assert run.checkpoint_purged_at is not None
    assert await event_types(session_factory, run_id)  # the audit stays
