"""Cancelling a run, and Approvals (S6).

Cancel: a queued run is cancelled at once; a running run stops at its next
step and writes nothing after the cancel -- no tool call, no answer, no job
result. Approvals: a consequential tool call pauses the run; approving runs
the action once and the run continues; rejecting skips it and the run stops
with what it has. The mechanism is proven with a test-only tool -- real write
tools arrive with S7/S8.
"""

import asyncio
import uuid
from collections.abc import Mapping

import pytest

from fdi.modules.agents.domain.responses import AgentResponse, ToolCall
from fdi.modules.agents.domain.runtime import WriteClass
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.agents.runtime.specs import RunConflict
from fdi.modules.agents.runtime.toolbox import Tool, ToolBox, retrieval_toolbox
from fdi.modules.jobs import JobRepository
from fdi.modules.research.graphs import AskGraph
from tests.integration.agents.runtime.conftest import (
    RecordingAgent,
    event_types,
    run_row,
    submit_run,
)

pytestmark = pytest.mark.integration


async def test_a_queued_run_is_cancelled_at_once(session_factory, make_runtime, user_id
                                                 ) -> None:
    agent = RecordingAgent([])
    service = make_runtime(agent)
    async with session_factory() as s:
        job = await JobRepository(s).create(job_id=str(uuid.uuid4()), user_id=user_id,
                                            kind="ask", params={}, correlation_id="c")
        await s.commit()
    run_id = await submit_run(session_factory, user_id, "q", api_job_id=job.id)
    async with session_factory() as s:
        run = await AgentRunService.cancel(s, run_id, user_id)
        await s.commit()
    assert run.status == "cancelled"
    # The message still arrives; it does nothing.
    assert await service.execute(run_id, 1) in ("finished", "cancel_requested")
    assert agent.calls == []
    async with session_factory() as s:
        assert (await JobRepository(s).get(job.id)).status == "failed"
    assert (await event_types(session_factory, run_id))[-1] == "run.cancelled"


async def test_cancelling_a_running_run_stops_it_before_its_next_write(
    session_factory, make_runtime, user_id
) -> None:
    loop = asyncio.get_running_loop()
    made: list[str] = []

    async def side_effect(arguments: Mapping[str, object], ctx: object) -> dict[str, object]:
        made.append("written")
        return {"ok": True}

    tool = Tool(name="write_note", schema={"type": "function",
                                           "function": {"name": "write_note"}},
                write_class=WriteClass.CONTROLLED_WRITE, call=side_effect,
                validate=lambda a: dict(a))
    graph = AskGraph(ToolBox([tool]))
    run_ids: list[str] = []

    class CancelWhileThinking(RecordingAgent):
        def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
            # The Invitee cancels while the model is mid-call (this runs in
            # the worker's thread; the cancel goes through the real service).
            async def cancel() -> None:
                async with session_factory() as s:
                    await AgentRunService.cancel(s, run_ids[0], user_id)
                    await s.commit()
            asyncio.run_coroutine_threadsafe(cancel(), loop).result(timeout=30)
            return super().complete(messages, tools, meta=meta, require_tool=require_tool)

    agent = CancelWhileThinking([AgentResponse(tool_calls=[
        ToolCall(id="w", name="write_note", arguments={"text": "x"})])])
    service = make_runtime(agent, graphs={"ask": graph})
    async with session_factory() as s:
        job = await JobRepository(s).create(job_id=str(uuid.uuid4()), user_id=user_id,
                                            kind="ask", params={}, correlation_id="c")
        await s.commit()
    run_ids.append(await submit_run(session_factory, user_id, "q", spec=graph,
                                    api_job_id=job.id))
    assert await service.execute(run_ids[0], 1) == "cancelled"

    assert made == []  # the tool call after the cancel never happened
    run = await run_row(session_factory, run_ids[0])
    assert run.status == "cancelled" and run.result is None
    async with session_factory() as s:
        assert await AgentRunRepository(s).invocations(run.id) == []
        served = await JobRepository(s).get(job.id)
    assert served.status == "failed" and served.result is None
    types = await event_types(session_factory, run.id)
    after = types[types.index("run.cancel_requested"):]
    assert not any(t.startswith("tool.") for t in after)
    assert after[-1] == "run.cancelled"


async def test_a_finished_run_cannot_be_cancelled(session_factory, make_runtime, user_id
                                                  ) -> None:
    service = make_runtime(RecordingAgent([AgentResponse(content="ok")]))
    run_id = await submit_run(session_factory, user_id, "q")
    await service.execute(run_id, 1)
    async with session_factory() as s:
        with pytest.raises(RunConflict):
            await AgentRunService.cancel(s, run_id, user_id)


# --- Approvals ---------------------------------------------------------------


def _approval_graph(deleted: list[str]) -> AskGraph:
    async def delete(arguments: Mapping[str, object], ctx: object) -> dict[str, object]:
        deleted.append(str(arguments.get("target")))
        return {"deleted": arguments.get("target")}

    tool = Tool(name="delete_report",
                schema={"type": "function", "function": {"name": "delete_report"}},
                write_class=WriteClass.CONSEQUENTIAL_WRITE, call=delete,
                validate=lambda a: dict(a))
    return AskGraph(retrieval_toolbox().with_tools(tool))


def _script() -> list[AgentResponse]:
    return [
        AgentResponse(tool_calls=[ToolCall(id="d1", name="delete_report",
                                           arguments={"target": "report-7"})]),
        AgentResponse(content="Deleted report-7."),
    ]


async def _pending_approval(session_factory, run_id: str):
    async with session_factory() as s:
        approvals = await AgentRunRepository(s).approvals(run_id)
    assert len(approvals) == 1
    return approvals[0]


async def test_a_consequential_write_waits_for_approval_then_runs_once(
    session_factory, make_runtime, user_id
) -> None:
    deleted: list[str] = []
    graph = _approval_graph(deleted)
    agent = RecordingAgent(_script())
    service = make_runtime(agent, graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "delete report 7", spec=graph)

    assert await service.execute(run_id, 1) == "awaiting_approval"
    run = await run_row(session_factory, run_id)
    assert run.status == "awaiting_approval" and run.lease_token is None
    approval = await _pending_approval(session_factory, run_id)
    assert (approval.status, approval.action) == ("pending", "delete_report")
    assert "target=report-7" in approval.arguments_summary
    assert deleted == []
    # A redelivery of the old message while waiting does nothing.
    assert await service.execute(run_id, 1) == "awaiting_approval"

    async with session_factory() as s:
        _, _outbox = await AgentRunService.decide_approval(
            s, run_id, approval.id, user_id=user_id, approve=True)
        await s.commit()
    assert await service.execute(run_id, 1) == "superseded"  # the stale message
    assert await service.execute(run_id, 2) == "completed"
    assert deleted == ["report-7"]
    assert (await run_row(session_factory, run_id)).result["answer"] == "Deleted report-7."
    types = await event_types(session_factory, run_id)
    assert types.index("approval.requested") < types.index("approval.decided") \
        < types.index("tool.started")


async def test_a_rejected_approval_skips_the_action_and_stops_the_run(
    session_factory, make_runtime, user_id
) -> None:
    deleted: list[str] = []
    graph = _approval_graph(deleted)
    agent = RecordingAgent(_script())
    service = make_runtime(agent, graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "delete report 7", spec=graph)
    await service.execute(run_id, 1)
    approval = await _pending_approval(session_factory, run_id)
    async with session_factory() as s:
        await AgentRunService.decide_approval(s, run_id, approval.id, user_id=user_id,
                                              approve=False)
        await s.commit()
    assert await service.execute(run_id, 2) == "completed_partial"
    assert deleted == []
    run = await run_row(session_factory, run_id)
    assert run.stop_reason == "approval_rejected"
    assert len(agent.calls) == 1  # never went back to the model
    async with session_factory() as s:
        (inv,) = await AgentRunRepository(s).invocations(run_id)
        approval = await AgentRunRepository(s).approval(run_id, approval.id)
    assert inv.status == "rejected"
    assert approval.status == "rejected" and approval.decided_by == user_id


async def test_an_approval_is_decided_once_and_only_by_the_runs_invitee(
    session_factory, make_runtime, user_id
) -> None:
    from tests.integration.agents.runtime.conftest import new_user

    graph = _approval_graph([])
    service = make_runtime(RecordingAgent(_script()), graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "q", spec=graph)
    await service.execute(run_id, 1)
    approval = await _pending_approval(session_factory, run_id)
    stranger = await new_user(session_factory)
    from fdi.modules.agents.runtime.specs import RunNotFound

    async with session_factory() as s:
        with pytest.raises(RunNotFound):
            await AgentRunService.decide_approval(s, run_id, approval.id, user_id=stranger,
                                                  approve=True)
    async with session_factory() as s:
        await AgentRunService.decide_approval(s, run_id, approval.id, user_id=user_id,
                                              approve=True)
        await s.commit()
    async with session_factory() as s:
        with pytest.raises(RunConflict):
            await AgentRunService.decide_approval(s, run_id, approval.id, user_id=user_id,
                                                  approve=False)


async def test_cancelling_a_run_awaiting_approval_withdraws_it(
    session_factory, make_runtime, user_id
) -> None:
    deleted: list[str] = []
    graph = _approval_graph(deleted)
    service = make_runtime(RecordingAgent(_script()), graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "q", spec=graph)
    await service.execute(run_id, 1)
    async with session_factory() as s:
        run = await AgentRunService.cancel(s, run_id, user_id)
        await s.commit()
    assert run.status == "cancelled"
    approval = await _pending_approval(session_factory, run_id)
    assert approval.status == "withdrawn"
    assert deleted == []
