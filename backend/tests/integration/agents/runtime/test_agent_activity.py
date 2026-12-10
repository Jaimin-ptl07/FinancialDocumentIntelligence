"""The Research chat's inline activity (UX4, #85, ADR-0021) over HTTP and the
real runtime:

* every plan, task, tool and Approval event a run persists fits the payload
  contract the frontend's types are generated from (`fdi.modules.agents.routers.events`);
* the plan names its checklist, each task carries its agent, title and plan
  item, and each tool call pairs its start and end by `call_id` under its task;
* a decision's note is kept on the Approval, in its `approval.decided` event,
  in the Audit event and in the Audit log's run summary;
* the Conversation's event stream interleaves run events and `answer.*` in
  the order they were written, across runs.
"""

import json
import uuid
from collections.abc import Mapping
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text as sa_text

from fdi.modules.agents.domain.responses import AgentResponse, ToolCall
from fdi.modules.agents.domain.runtime import EventType, WriteClass, event
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.routers.events import RUN_EVENT_PAYLOADS
from fdi.modules.agents.runtime.toolbox import Tool, retrieval_toolbox
from fdi.modules.audit.repositories.log import agent_run_summary
from fdi.modules.research.graphs import AskGraph
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.platform.config import get_settings
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.agents.runtime.conftest import (
    RecordingAgent,
    new_user,
    run_row,
    submit_run,
)
from tests.integration.agents.runtime.supervisor_support import (
    Acme,
    RoleAgent,
    call,
    reply,
    seed_acme,
    text,
)
from tests.integration.conftest import INVITEE_PASSWORD, authenticate

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def _leave_nothing_behind(session_factory):
    """These tests share the database with the ops and outbox tests that sort
    after them, which read fleet-wide state (the last hour's finished runs,
    unpublished outbox rows). Runs made here end cancelled or out of that
    window, and their outbox rows count as sent."""
    async with session_factory() as s:
        started = (await s.execute(sa_text("SELECT clock_timestamp()"))).scalar_one()
    yield
    async with session_factory() as s:
        await s.execute(sa_text(
            "UPDATE agent_run SET status = CASE WHEN status IN "
            "('queued', 'running', 'awaiting_approval') THEN 'cancelled' ELSE status END, "
            "finished_at = now() - interval '1 day' WHERE created_at >= :t"), {"t": started})
        await s.execute(sa_text(
            "UPDATE outbox_event SET published_at = now() "
            "WHERE published_at IS NULL AND created_at >= :t"), {"t": started})
        await s.commit()


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


@pytest.fixture
async def make_client(postgres_url, minio_endpoint, amqp_url, redis_url, monkeypatch,
                      session_factory, _checkpoints):
    @asynccontextmanager
    async def _make(user_id: str | None = None):
        for key, value in {
            "FDI_DATABASE_URL": postgres_url, "FDI_BROKER_URL": amqp_url,
            "FDI_RESULT_BACKEND": redis_url, "FDI_S3_ENDPOINT": minio_endpoint,
            "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
            "FDI_AUTH_SECRET": TEST_SIGNING_SECRET, "FDI_RATE_LIMIT_MAX_CONCURRENT_JOBS": "50",
        }.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        from fdi.api.app import create_app
        from fdi.modules.agents.dependencies import get_agent_client

        uid = user_id or await new_user(session_factory)
        async with session_factory() as s:
            email = (await s.execute(sa_text("SELECT email FROM app_user WHERE id = :id"),
                                     {"id": uid})).scalar_one()
        app = create_app()
        app.dependency_overrides[get_agent_client] = lambda: RoleAgent({})
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            await authenticate(client, (email, INVITEE_PASSWORD))
            yield client

    return _make


async def _events(session_factory, run_id: str) -> list[tuple[int, str, dict[str, object]]]:
    async with session_factory() as s:
        rows = await AgentRunRepository(s).events(run_id)
    return [(r.seq, r.type, dict(r.payload)) for r in rows]


def _assert_contract(events: list[tuple[int, str, dict[str, object]]]) -> int:
    """Every activity event fits its payload model; returns how many did."""
    checked = 0
    for _, kind, payload in events:
        model = RUN_EVENT_PAYLOADS.get(kind)
        if model is not None:
            model.model_validate(payload)
            checked += 1
    return checked


# --- the supervisor's plan, tasks and tool calls -----------------------------


async def test_an_investigation_s_events_carry_what_the_activity_block_draws(
    make_client, make_runtime, acme, session_factory
) -> None:
    figure = {"text": "Other income was ₹4,402 crore in FY2025-26", "kind": "figure",
              "evidence_ids": [acme.fact("TOTOTIN")], "concept": "TOTOTIN",
              "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "4,402",
              "unit": "crore", "company_id": acme.company_id}
    async with make_client() as client:
        cid = (await client.post("/api/v1/conversations",
                                 json={"company_ids": [acme.company_id]})).json()[
            "conversation_id"]
        posted = (await client.post(f"/api/v1/conversations/{cid}/messages",
                                    json={"message": "Why did other income rise?"})).json()
        agent = RoleAgent({
            "understand": [reply({"intent": "investigation", "fiscal_years": ["FY2025-26"],
                                  "basis": "consolidated"})],
            "plan": [reply({"tasks": [
                {"key": "t1", "specialist": "research", "description": "Find other income"},
                {"key": "t2", "specialist": "research", "depends_on": ["t1"],
                 "description": "Explain the change in other income\nwith the note"}]})],
            "research:Find other income": [
                call("get_financial_fact", concept="TOTOTIN", fiscal_year="FY2025-26"),
                reply({"claims": [figure]})],
            "research:Explain the change": [
                call("get_note_references", evidence_id=acme.other_income_line),
                reply({"claims": []})],
            "synthesize": [text("Other income was ₹4,402 crore [1].")],
        })
        runtime = make_runtime(agent, graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
        assert await runtime.execute(posted["run_id"], 1) == "completed"

        events = await _events(session_factory, posted["run_id"])
        assert _assert_contract(events) >= 8

        (plan,) = [p for _, k, p in events if k == "plan.created"]
        assert plan["task_keys"] == ["t1", "t2"]
        assert plan["task_specialists"] == ["research", "research"]
        # A title is the description's first line: no prose past it.
        assert plan["task_titles"] == ["Find other income", "Explain the change in other income"]

        started = [p for _, k, p in events if k == "task.started"]
        planned = {p["key"]: p for p in started if p.get("key")}
        assert set(planned) == {"t1", "t2"}
        assert planned["t1"]["agent"] == "research"
        assert planned["t1"]["title"] == "Find other income"
        completed = {p["task_id"]: p for _, k, p in events if k == "task.completed"}
        assert completed[planned["t1"]["task_id"]]["title"] == "Find other income"
        assert completed[planned["t1"]["task_id"]]["status"] == "completed"

        tools_started = [p for _, k, p in events if k == "tool.started"]
        # A call id is the model's, unique within its turn: a row is keyed by
        # its task, step and call id.
        tools_done = {(p["task_id"], p["step"], p["call_id"]): p
                      for _, k, p in events if k == "tool.completed"}
        assert {p["tool"] for p in tools_started} == {"get_financial_fact",
                                                      "get_note_references"}
        for s in tools_started:
            done = tools_done[(s["task_id"], s["step"], s["call_id"])]
            assert done["tool"] == s["tool"]
            assert isinstance(done["duration_ms"], int) and done["preview"]
        fact = next(p for p in tools_started if p["tool"] == "get_financial_fact")
        assert fact["task_id"] == planned["t1"]["task_id"]
        assert "concept=TOTOTIN" in str(fact["args"])
        assert "fiscal_year=FY2025-26" in str(fact["args"])

        # The order the client folds: activity, then the answer, then the end.
        page = (await client.get(f"/api/v1/conversations/{cid}/events")).json()["events"]
        types = [e["type"] for e in page]
        seqs = [e["seq"] for e in page]
        assert seqs == sorted(seqs)
        last_tool = max(i for i, t in enumerate(types) if t == "tool.completed")
        assert last_tool < types.index("answer.completed") < types.index("run.completed")


# --- the interleaved stream --------------------------------------------------


async def test_the_conversation_stream_interleaves_run_events_and_answer_pieces_in_order(
    make_client, session_factory
) -> None:
    """A live run's answer pieces arrive between its other events, exactly in
    the order they were written; a second run's events follow the first's."""
    async with make_client() as client:
        cid = (await client.post("/api/v1/conversations", json={})).json()["conversation_id"]
        first = (await client.post(f"/api/v1/conversations/{cid}/messages",
                                   json={"message": "First question"})).json()["run_id"]
        second = (await client.post(f"/api/v1/conversations/{cid}/messages",
                                    json={"message": "Second question"})).json()["run_id"]
        written: list[tuple[str, str]] = []
        async with session_factory() as s:
            repo = AgentRunRepository(s)
            for run_id in (first, second):
                shown = {"call_id": f"c-{run_id[:4]}", "task_id": None, "args": "q=x"}
                for ev in (
                    event(EventType.TOOL_STARTED, tool="search", step=1, **shown),
                    event(EventType.ANSWER_DELTA, answer_id="a1", index=0, count=2,
                          kind="answer", text="Revenue was "),
                    event(EventType.TOOL_COMPLETED, tool="search", step=1, ok=True,
                          duration_ms=3, evidence=0, preview="results: 0 items", **shown),
                    event(EventType.ANSWER_DELTA, answer_id="a1", index=1, count=2,
                          kind="answer", text="known."),
                ):
                    await repo.append_event(run_id, ev)
                    written.append((run_id, ev.type.value))
            await s.commit()

        page = (await client.get(f"/api/v1/conversations/{cid}/events")).json()
        served = [(e["run_id"], e["type"]) for e in page["events"]
                  if e["type"] != "run.queued"]
        assert served == written
        assert page["finished"] is False  # both runs are still live
        for e in page["events"]:
            assert e["id"] == f"{e['run_id']}:{e['seq']}"
        # Resuming after the first run's answer piece skips nothing after it.
        cursor = next(e["id"] for e in page["events"]
                      if e["run_id"] == first and e["type"] == "answer.delta")
        rest = (await client.get(f"/api/v1/conversations/{cid}/events",
                                 params={"after": cursor})).json()["events"]
        assert [e["id"] for e in rest] == [
            e["id"] for e in page["events"]][[e["id"] for e in page["events"]].index(cursor) + 1:]


# --- the Approval and its note -----------------------------------------------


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
    return [AgentResponse(tool_calls=[ToolCall(id="d1", name="delete_report",
                                               arguments={"target": "report-7"})]),
            AgentResponse(content="Deleted report-7.")]


async def test_a_decision_s_note_is_kept_and_shown_wherever_the_decision_is(
    make_client, make_runtime, session_factory
) -> None:
    user_id = await new_user(session_factory)
    deleted: list[str] = []
    graph = _approval_graph(deleted)
    runtime = make_runtime(RecordingAgent(_script()), graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "delete report 7", spec=graph)
    assert await runtime.execute(run_id, 1) == "awaiting_approval"

    events = await _events(session_factory, run_id)
    (requested,) = [p for _, k, p in events if k == "approval.requested"]
    assert requested["action"] == "delete_report" and requested["tool"] == "delete_report"
    assert requested["call_id"] == "d1"
    assert "target=report-7" in str(requested["summary"])
    assert "waits for your decision" in str(requested["reason"])

    async with make_client(user_id) as client:
        too_long = await client.post(f"/api/v1/agent-runs/{run_id}/approvals/"
                                     f"{requested['approval_id']}",
                                     json={"decision": "approve", "note": "x" * 1001})
        assert too_long.status_code == 422
        r = await client.post(f"/api/v1/agent-runs/{run_id}/approvals/"
                              f"{requested['approval_id']}",
                              json={"decision": "approve",
                                    "note": "  Report 7 is a duplicate upload.  "})
        assert r.status_code == 202, r.text
        (approval,) = r.json()["approvals"]
        assert approval["note"] == "Report 7 is a duplicate upload."
        assert approval["status"] == "approved"

        async with session_factory() as s:
            email = (await s.execute(sa_text("SELECT email FROM app_user WHERE id = :id"),
                                     {"id": user_id})).scalar_one()
            audit = (await s.execute(sa_text(
                "SELECT id, details FROM audit_event WHERE action = 'approval.decided' "
                "AND subject_id = :id"), {"id": requested["approval_id"]})).one()
            summary = await agent_run_summary(s, run_id)
        assert audit.details["note"] == "Report 7 is a duplicate upload."
        assert summary is not None
        (decided_row,) = summary["approvals"]  # type: ignore[misc]
        assert decided_row["note"] == "Report 7 is a duplicate upload."
        # The Audit log's drawer reads the same summary.
        drawer = (await client.get(f"/api/v1/audit-events/{audit.id}")).json()
        assert drawer["agent_run"]["approvals"][0]["note"] == "Report 7 is a duplicate upload."

    events = await _events(session_factory, run_id)
    (decided,) = [p for _, k, p in events if k == "approval.decided"]
    assert decided == {"approval_id": requested["approval_id"], "decision": "approved",
                       "note": "Report 7 is a duplicate upload.", "action": "delete_report",
                       "decided_by": user_id, "decided_by_email": email}

    assert await runtime.execute(run_id, 2) == "completed"
    assert deleted == ["report-7"]
    events = await _events(session_factory, run_id)
    assert _assert_contract(events) >= 4
    (started,) = [p for _, k, p in events if k == "tool.started"]
    (done,) = [p for _, k, p in events if k == "tool.completed"]
    assert started["call_id"] == done["call_id"] == "d1"
    assert done["preview"] == "deleted: report-7"
    json.dumps([p for _, _, p in events])  # flat, serialisable payloads


async def test_a_decision_without_a_note_stores_none(make_client, make_runtime,
                                                     session_factory) -> None:
    user_id = await new_user(session_factory)
    graph = _approval_graph([])
    runtime = make_runtime(RecordingAgent(_script()), graphs={"ask": graph})
    run_id = await submit_run(session_factory, user_id, "delete report 7", spec=graph)
    await runtime.execute(run_id, 1)
    approval_id = next(p["approval_id"] for _, k, p in await _events(session_factory, run_id)
                       if k == "approval.requested")
    async with make_client(user_id) as client:
        r = await client.post(f"/api/v1/agent-runs/{run_id}/approvals/{approval_id}",
                              json={"decision": "reject", "note": "   "})
        assert r.status_code == 202
        assert r.json()["approvals"][0]["note"] is None
    async with session_factory() as s:
        details = (await s.execute(sa_text(
            "SELECT details FROM audit_event WHERE subject_id = :id"),
            {"id": approval_id})).scalar_one()
    assert "note" not in details
    assert await runtime.execute(run_id, 2) == "completed_partial"
    assert (await run_row(session_factory, run_id)).stop_reason == "approval_rejected"
    rejected = [p for _, k, p in await _events(session_factory, run_id)
                if k == "tool.completed"]
    assert rejected[0]["rejected"] is True and rejected[0]["preview"].startswith("not run")
    assert str(uuid.UUID(approval_id)) == approval_id
