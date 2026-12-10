"""`/ask` re-hosted on the agent runtime answers exactly as the loop did (S6).

The proof is behavioural and total: the SAME scripted model, run once through
`answer_question` (today's loop) and once as an Agent run, is sent the SAME
messages on every call and produces the SAME answer, citations and tool
trace. Then: what the Invitee sees -- status, the event timeline, usage --
and what bounds a run -- its budget.
"""

import uuid

import pytest

from fdi.modules.agents.domain.responses import AgentResponse, ToolCall
from fdi.modules.agents.domain.runtime import Budget
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.ask import answer_question, exhausted_answer
from fdi.modules.agents.tools.retrieval import AgentContext
from fdi.modules.jobs import JobRepository
from fdi.modules.research.graphs import AskGraph
from fdi.modules.usage.models import LlmUsageEvent
from fdi.shared.llm.pricing import LlmCallUsage
from tests.integration.agents.runtime.conftest import (
    BIG_BUDGET,
    RecordingAgent,
    event_types,
    run_row,
    submit_run,
)
from tests.integration.agents.test_ask import marked_doc  # noqa: F401 -- fixture

pytestmark = pytest.mark.integration


def _script(doc_id: str, marker: str) -> list[AgentResponse]:
    query = f"Total Assets 100 {marker}"
    return [
        AgentResponse(tool_calls=[
            ToolCall(id="c1", name="search", arguments={"query": query}),
            ToolCall(id="c2", name="get_tables", arguments={"doc_id": doc_id}),
        ], usage=LlmCallUsage(model="gpt-test", input_tokens=1000, output_tokens=50,
                              duration_ms=5)),
        AgentResponse(tool_calls=[
            ToolCall(id="c1", name="no_such_tool", arguments={}),
        ], usage=LlmCallUsage(model="gpt-test", input_tokens=2000, output_tokens=40,
                              duration_ms=5)),
        AgentResponse(content=f"Total Assets were 100 (see {doc_id}:s0).",
                      usage=LlmCallUsage(model="gpt-test", input_tokens=3000, output_tokens=30,
                                         duration_ms=5)),
    ]


async def test_the_run_answers_exactly_as_the_loop_did(
    session_factory, store, marked_doc, make_runtime, user_id  # noqa: F811
) -> None:
    doc, marker, embedder, vector_store = marked_doc
    question = f"What were total assets, marker {marker}?"

    loop_agent = RecordingAgent(_script(doc.id, marker))
    async with session_factory() as s:
        ctx = AgentContext(session=s, store=store, embedder=embedder,
                           vector_store=vector_store, graph_store=None)
        expected = await answer_question(question=question, ctx=ctx,
                                         agent_client=loop_agent, max_rounds=5)
        await s.rollback()

    run_agent = RecordingAgent(_script(doc.id, marker))
    service = make_runtime(run_agent, embedder=embedder, vector_store=vector_store)
    async with session_factory() as s:
        job = await JobRepository(s).create(job_id=str(uuid.uuid4()), user_id=user_id,
                                            kind="ask", params={"question": question},
                                            correlation_id=str(uuid.uuid4()))
        await s.commit()
    run_id = await submit_run(session_factory, user_id, question, api_job_id=job.id)
    assert await service.execute(run_id, 1) == "completed"

    # The model saw the same conversation, call for call...
    assert run_agent.seen == loop_agent.seen
    # ...and the job serves the same body the loop returned.
    async with session_factory() as s:
        served = (await JobRepository(s).get(job.id))
    assert served is not None and served.status == "succeeded"
    assert served.result == expected
    assert expected["citations"], "the fixture must produce citations to compare"

    run = await run_row(session_factory, run_id)
    assert run.status == "completed" and run.stop_reason is None
    # O5: every finished run also carries its quality scores.
    result = dict(run.result)
    assert set(result.pop("quality")) >= {"zero_tool_tasks", "budget_truncated"}
    assert result == {"answer": expected["answer"], "citations": expected["citations"]}
    assert (run.steps, run.tool_calls) == (3, 3)
    assert (run.input_tokens, run.output_tokens) == (6000, 120)


async def test_the_timeline_shows_stages_tools_and_evidence_never_reasoning(
    session_factory, marked_doc, make_runtime, user_id  # noqa: F811
) -> None:
    doc, marker, embedder, vector_store = marked_doc
    service = make_runtime(RecordingAgent(_script(doc.id, marker)), embedder=embedder,
                           vector_store=vector_store)
    run_id = await submit_run(session_factory, user_id, f"assets? {marker}")
    await service.execute(run_id, 1)

    types = await event_types(session_factory, run_id)
    assert types[:4] == ["run.queued", "run.started", "task.started", "agent.started"]
    assert types[-2:] == ["task.completed", "run.completed"]
    assert types.count("agent.step") == 3
    assert types.count("tool.started") == types.count("tool.completed") == 3
    assert "evidence.found" in types

    async with session_factory() as s:
        events = await AgentRunRepository(s).events(run_id)
    for ev in events:
        for value in ev.payload.values():
            # Structured scalars only, and never the model's prose or the
            # tool arguments it wrote.
            assert not isinstance(value, dict)
            assert marker not in str(value)
    done = events[-1].payload
    assert done["status"] == "completed" and done["citations"] > 0


async def test_spend_is_recorded_against_the_run_and_its_job(
    session_factory, marked_doc, make_runtime, user_id  # noqa: F811
) -> None:
    from sqlalchemy import select

    doc, marker, embedder, vector_store = marked_doc
    service = make_runtime(RecordingAgent(_script(doc.id, marker)), embedder=embedder,
                           vector_store=vector_store)
    async with session_factory() as s:
        job = await JobRepository(s).create(job_id=str(uuid.uuid4()), user_id=user_id,
                                            kind="ask", params={}, correlation_id="c")
        await s.commit()
    run_id = await submit_run(session_factory, user_id, "q", api_job_id=job.id)
    await service.execute(run_id, 1)
    async with session_factory() as s:
        rows = list(await s.scalars(select(LlmUsageEvent)
                                    .where(LlmUsageEvent.agent_run_id == run_id)))
    assert len(rows) == 3
    assert {r.api_job_id for r in rows} == {job.id}
    assert {r.source for r in rows} == {"ask_agent"}
    assert sum(r.input_tokens for r in rows) == 6000


async def test_running_out_of_rounds_is_a_partial_answer_like_the_loop(
    session_factory, make_runtime, user_id
) -> None:
    calls = [AgentResponse(tool_calls=[ToolCall(id=f"c{i}", name="search",
                                                arguments={"query": "x"})])
             for i in range(2)]
    service = make_runtime(RecordingAgent(calls))
    run_id = await submit_run(session_factory, user_id, "q", params={"max_rounds": 2})
    assert await service.execute(run_id, 1) == "completed_partial"
    run = await run_row(session_factory, run_id)
    assert run.stop_reason == "max_steps"
    assert run.result["answer"] == exhausted_answer(2)
    assert run.budget["max_steps"] == 2


async def test_the_token_budget_stops_the_run_with_what_it_found(
    session_factory, make_runtime, user_id
) -> None:
    agent = RecordingAgent([
        AgentResponse(tool_calls=[ToolCall(id="c1", name="search", arguments={"query": "x"})],
                      usage=LlmCallUsage(model="m", input_tokens=900, output_tokens=200,
                                         duration_ms=1)),
    ])
    service = make_runtime(agent)
    budget = Budget(max_steps=12, max_tokens=1000)
    run_id = await submit_run(session_factory, user_id, "q", budget=budget)
    assert await service.execute(run_id, 1) == "completed_partial"
    run = await run_row(session_factory, run_id)
    assert run.stop_reason == "max_tokens"
    assert len(agent.calls) == 1  # never asked the model again
    assert "token budget" in run.result["answer"]


async def test_the_tool_call_budget_is_enforced_by_the_runtime_not_the_model(
    session_factory, make_runtime, user_id
) -> None:
    agent = RecordingAgent([
        AgentResponse(tool_calls=[
            ToolCall(id="a", name="search", arguments={"query": "1"}),
            ToolCall(id="b", name="search", arguments={"query": "2"}),
            ToolCall(id="c", name="search", arguments={"query": "3"}),
        ]),
    ])
    service = make_runtime(agent, graphs={"ask": AskGraph(max_tool_calls=2)})
    run_id = await submit_run(session_factory, user_id, "q", spec=AskGraph(max_tool_calls=2))
    assert await service.execute(run_id, 1) == "completed_partial"
    run = await run_row(session_factory, run_id)
    assert (run.stop_reason, run.tool_calls) == ("max_tool_calls", 2)
    async with session_factory() as s:
        made = await AgentRunRepository(s).invocations(run_id)
    assert [i.tool_call_id for i in made] == ["a", "b"]


async def test_the_budget_is_snapshotted_at_submit(session_factory, user_id) -> None:
    run_id = await submit_run(session_factory, user_id, "q", params={"max_rounds": 30},
                              budget=BIG_BUDGET)
    run = await run_row(session_factory, run_id)
    # A request may lower a limit, never raise one past configuration.
    assert run.budget["max_steps"] == 12
    assert run.budget["max_tool_calls_per_task"] == 25  # /ask's own cap
