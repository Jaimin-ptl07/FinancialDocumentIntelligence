"""`/api/v1/agent-runs` and `/ask` on the runtime, over HTTP (S6).

The app is wired to real Postgres, MinIO, RabbitMQ and Redis; no worker
consumes the broker, so a test plays the worker by executing the run
eagerly -- the same split as tests/integration/test_jobs.py.

Since S7, `/ask` submits a `supervisor` run (its whole-graph contract is
tests/integration/agents/runtime/test_conversations_api.py). The API tests
here drive a plain `ask` graph run, submitted directly: they are about the
runtime's HTTP surface, which is the same for every graph.
"""

import json
import uuid
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from fdi.core.config import get_settings
from fdi.modules.agents.domain.responses import AgentResponse, ToolCall
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.agents.runtime.conftest import RecordingAgent, new_user, submit_run
from tests.integration.conftest import INVITEE_PASSWORD, authenticate

pytestmark = pytest.mark.integration


@pytest.fixture
async def make_client(postgres_url, minio_endpoint, amqp_url, redis_url, monkeypatch,
                      session_factory, _checkpoints):
    @asynccontextmanager
    async def _make(user_id: str | None = None, agent=None):
        env = {
            "FDI_DATABASE_URL": postgres_url, "FDI_BROKER_URL": amqp_url,
            "FDI_RESULT_BACKEND": redis_url, "FDI_S3_ENDPOINT": minio_endpoint,
            "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
            "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
            # One expensive job in flight at a time is the default; these
            # tests queue several per Invitee.
            "FDI_RATE_LIMIT_MAX_CONCURRENT_JOBS": "50",
        }
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        from fdi.main import create_app
        from fdi.modules.agents.dependencies import get_agent_client

        uid = user_id or await new_user(session_factory)
        async with session_factory() as s:
            email = (await s.execute(text("SELECT email FROM app_user WHERE id = :id"),
                                     {"id": uid})).scalar_one()
        app = create_app()
        app.dependency_overrides[get_agent_client] = lambda: agent or RecordingAgent([])
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            await authenticate(client, (email, INVITEE_PASSWORD))
            yield client

    return _make


async def _ask(client, question: str = "What were total assets?") -> tuple[str, str]:
    r = await client.post("/ask", json={"question": question})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    for summary in (await client.get("/api/v1/agent-runs")).json()["runs"]:
        run = (await client.get(f"/api/v1/agent-runs/{summary['run_id']}")).json()
        if run["api_job_id"] == job_id:
            return job_id, run["run_id"]
    raise AssertionError(f"no Agent run behind job {job_id}")


async def _ask_run(make_client, session_factory):  # type: ignore[no-untyped-def]
    """A client and an `ask` graph run owned by its Invitee, still queued."""
    uid = await new_user(session_factory)
    return make_client(uid), await submit_run(session_factory, uid, "What were total assets?")


def _script() -> list[AgentResponse]:
    return [
        AgentResponse(tool_calls=[ToolCall(id="c1", name="search", arguments={"query": "x"})]),
        AgentResponse(content="The answer."),
    ]


async def test_ask_queues_a_supervisor_run_behind_the_same_job_contract(
    make_client, session_factory
) -> None:
    async with make_client() as client:
        job_id, run_id = await _ask(client)
        assert (await client.get(f"/jobs/{job_id}")).json()["status"] == "queued"
        run = (await client.get(f"/api/v1/agent-runs/{run_id}")).json()
        assert (run["status"], run["graph"]) == ("queued", SUPERVISOR_GRAPH)
        # Committed with the run and published by the API's fast path.
        async with session_factory() as s:
            published = (await s.execute(text(
                "SELECT published_at IS NOT NULL FROM outbox_event "
                "WHERE payload->>'run_id' = :id"), {"id": run_id})).scalar_one()
        assert published


async def test_a_run_is_followed_over_the_api_from_queued_to_completed(
    make_client, make_runtime, session_factory
) -> None:
    opened, run_id = await _ask_run(make_client, session_factory)
    async with opened as client:
        run = (await client.get(f"/api/v1/agent-runs/{run_id}")).json()
        assert (run["status"], run["graph"]) == ("queued", "ask")

        assert await make_runtime(RecordingAgent(_script())).execute(run_id, 1) == "completed"

        run = (await client.get(f"/api/v1/agent-runs/{run_id}")).json()
        assert run["status"] == "completed"
        assert run["usage"]["steps"] == 2 and run["usage"]["tool_calls"] == 1
        assert run["result"]["answer"] == "The answer."
        assert run["usage"]["duration_s"] is not None

        tasks = (await client.get(f"/api/v1/agent-runs/{run_id}/tasks")).json()["tasks"]
        assert [(t["specialist"], t["status"], t["tool_calls"]) for t in tasks] == [
            ("ask", "completed", 1)]


async def test_events_replay_in_pages_and_resume_after_a_sequence_number(
    make_client, make_runtime, session_factory
) -> None:
    opened, run_id = await _ask_run(make_client, session_factory)
    async with opened as client:
        await make_runtime(RecordingAgent(_script())).execute(run_id, 1)

        page = (await client.get(f"/api/v1/agent-runs/{run_id}/events?limit=3")).json()
        assert [e["seq"] for e in page["events"]] == [1, 2, 3] and not page["finished"]
        rest = (await client.get(
            f"/api/v1/agent-runs/{run_id}/events?after={page['next_after']}")).json()
        assert rest["events"][0]["seq"] == 4 and rest["finished"]
        assert rest["events"][-1]["type"] == "run.completed"


def _parse_sse(body: str) -> list[dict[str, object]]:
    events = []
    for block in body.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines()
                      if ": " in line and not line.startswith(":"))
        if "data" in fields:
            events.append({"id": int(fields["id"]), "event": fields["event"],
                           "data": json.loads(fields["data"])})
    return events


async def test_the_stream_delivers_every_event_once_in_order_and_resumes(
    make_client, make_runtime, session_factory
) -> None:
    opened, run_id = await _ask_run(make_client, session_factory)
    async with opened as client:
        await make_runtime(RecordingAgent(_script())).execute(run_id, 1)

        r = await client.get(f"/api/v1/agent-runs/{run_id}/events",
                             headers={"Accept": "text/event-stream"})
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["cache-control"] == "no-cache"
        full = _parse_sse(r.text)
        assert [e["id"] for e in full] == list(range(1, len(full) + 1))
        assert full[-1]["event"] == "run.completed"

        # A dropped connection reconnects with the last id it saw.
        r = await client.get(f"/api/v1/agent-runs/{run_id}/events",
                             headers={"Accept": "text/event-stream", "Last-Event-ID": "4"})
        resumed = _parse_sse(r.text)
        assert [e["id"] for e in resumed] == [e["id"] for e in full][4:]


async def test_a_live_stream_follows_a_run_as_it_happens(make_client, make_runtime,
                                                      session_factory) -> None:
    import asyncio

    opened, run_id = await _ask_run(make_client, session_factory)
    async with opened as client:
        service = make_runtime(RecordingAgent(_script()))

        async def follow() -> list[dict[str, object]]:
            r = await client.get(f"/api/v1/agent-runs/{run_id}/events?stream=true")
            return _parse_sse(r.text)

        follower = asyncio.create_task(follow())
        await asyncio.sleep(0.5)  # subscribed while the run is still queued
        await service.execute(run_id, 1)
        events = await asyncio.wait_for(follower, timeout=60)
    assert events[0]["event"] == "run.queued"
    assert events[-1]["event"] == "run.completed"
    assert [e["id"] for e in events] == list(range(1, len(events) + 1))


async def test_a_run_is_visible_only_to_its_invitee(make_client) -> None:
    async with make_client() as owner:
        _, run_id = await _ask(owner)
    async with make_client() as other:
        for method, path in [
            ("GET", f"/api/v1/agent-runs/{run_id}"),
            ("GET", f"/api/v1/agent-runs/{run_id}/tasks"),
            ("GET", f"/api/v1/agent-runs/{run_id}/events"),
            ("POST", f"/api/v1/agent-runs/{run_id}/cancel"),
            ("POST", f"/api/v1/agent-runs/{run_id}/resume"),
        ]:
            r = await other.request(method, path)
            assert r.status_code == 404, (method, path, r.status_code)
        r = await other.post(f"/api/v1/agent-runs/{run_id}/approvals/{uuid.uuid4()}",
                             json={"decision": "approve"})
        assert r.status_code == 404
        assert run_id not in {x["run_id"] for x in
                              (await other.get("/api/v1/agent-runs")).json()["runs"]}


async def test_cancel_over_http(make_client, make_runtime, session_factory) -> None:
    async with make_client() as client:
        job_id, run_id = await _ask(client)
        r = await client.post(f"/api/v1/agent-runs/{run_id}/cancel")
        assert r.status_code == 202 and r.json()["status"] == "cancelled"
        again = await client.post(f"/api/v1/agent-runs/{run_id}/cancel")
        assert again.status_code == 202 and again.json()["status"] == "cancelled"
        assert (await client.get(f"/jobs/{job_id}")).json()["status"] == "failed"

        async with session_factory() as s:
            uid = str((await s.execute(text("SELECT user_id FROM agent_run WHERE id = :id"),
                                       {"id": run_id})).scalar_one())
        done = await submit_run(session_factory, uid, "q")
        service = make_runtime(RecordingAgent([AgentResponse(content="ok")]))
        assert await service.execute(done, 1) == "completed"
        assert (await client.post(f"/api/v1/agent-runs/{done}/cancel")).status_code == 409
        assert (await client.post(f"/api/v1/agent-runs/{done}/resume")).status_code == 409


async def test_ask_validates_its_request(make_client) -> None:
    async with make_client() as client:
        assert (await client.post("/ask", json={"question": ""})).status_code == 422
        r = await client.post("/ask", json={"question": "q", "max_rounds": 0})
        assert r.status_code == 422


async def test_the_activity_list_narrows_to_a_company_and_says_what_each_run_spent(
    make_client, session_factory
) -> None:
    """S9: a Company overview's recent agent activity, and the activity
    page's columns, without opening each run."""
    from sqlalchemy import text as sa_text

    async with session_factory() as s:
        company_id = (await s.execute(sa_text(
            "INSERT INTO company (id, cin, name) VALUES (:id, :cin, 'Acme') RETURNING id"),
            {"id": str(uuid.uuid4()), "cin": f"L{uuid.uuid4().hex[:20].upper()}"})).scalar_one()
        await s.commit()
    uid = await new_user(session_factory)
    about = await submit_run(session_factory, uid, "About Acme", company_id=company_id)
    await submit_run(session_factory, uid, "About nothing in particular")
    async with make_client(uid) as client:
        listed = await client.get("/api/v1/agent-runs", params={"company_id": company_id})
    runs = listed.json()["runs"]
    assert [r["run_id"] for r in runs] == [about]
    assert runs[0]["company_id"] == company_id
    assert {k: runs[0][k] for k in ("tool_calls", "input_tokens", "output_tokens",
                                    "dispatch_version")} == {
        "tool_calls": 0, "input_tokens": 0, "output_tokens": 0, "dispatch_version": 1}


async def test_resuming_sent_again_is_answered_as_the_first_time(
    make_client, session_factory
) -> None:
    """Without a key the second is refused: the run is no longer failed (#231)."""
    opened, run_id = await _ask_run(make_client, session_factory)
    async with session_factory() as s:
        await s.execute(text("UPDATE agent_run SET status = 'failed' WHERE id = :id"),
                        {"id": run_id})
        await s.commit()
    url, key = f"/api/v1/agent-runs/{run_id}/resume", {"Idempotency-Key": str(uuid.uuid4())}
    async with opened as client:
        first, again = [await client.post(url, headers=key) for _ in range(2)]
        assert (await client.post(url)).status_code == 409
    assert (first.status_code, again.status_code) == (202, 202), first.text
    assert first.json() == again.json() and first.json()["status"] == "queued"
    assert first.json()["dispatch_version"] == 2
