"""`/api/v1/conversations` over HTTP (S7): a thread of questions about one
Company; a follow-up run starts from the Claims earlier runs verified; only
the Invitee who owns a Conversation can see or touch it; `/ask` runs the
supervisor and keeps its response contract."""

import json
import uuid
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text as sa_text

from fdi.core.config import get_settings
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.agents.runtime.conftest import new_user, run_row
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
        from fdi.main import create_app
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


def _runtime(make_runtime, agent):  # type: ignore[no-untyped-def]
    return make_runtime(agent, graphs={SUPERVISOR_GRAPH: SupervisorGraph()})


def _revenue(acme: Acme) -> dict[str, object]:
    return {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
            "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
            "unit": "crore"}


async def test_a_conversation_answers_and_a_follow_up_builds_on_verified_claims(
    make_client, make_runtime, acme
) -> None:
    async with make_client() as client:
        r = await client.post("/api/v1/conversations",
                              json={"title": "ACME FY26", "company_id": acme.company_id})
        assert r.status_code == 201, r.text
        conversation_id = r.json()["conversation_id"]

        posted = await client.post(f"/api/v1/conversations/{conversation_id}/messages",
                                   json={"message": "What was revenue in FY2025-26?"})
        assert posted.status_code == 202, posted.text
        first = posted.json()
        assert first["status"] == "queued" and first["conversation_id"] == conversation_id

        agent = RoleAgent({
            # The Company comes from the Conversation: the question names none.
            "understand": [reply({"intent": "lookup", "fiscal_years": ["FY2025-26"]})],
            "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                         reply({"claims": [_revenue(acme)]})],
            "synthesize": [text("Revenue was ₹2,67,021 crore [1].")],
        })
        assert await _runtime(make_runtime, agent).execute(first["run_id"], 1) == "completed"

        thread = (await client.get(f"/api/v1/conversations/{conversation_id}/messages")).json()
        roles = [(m["role"], m["kind"]) for m in thread["messages"]]
        assert roles == [("user", "question"), ("assistant", "answer")]
        answer = thread["messages"][1]
        assert answer["claims"][0]["status"] == "verified"
        assert answer["citations"][0]["doc_id"] == acme.doc_2026
        assert thread["messages"][0]["run_status"] == "completed"

        follow = (await client.post(f"/api/v1/conversations/{conversation_id}/messages",
                                    json={"message": "And how did profit compare?"})).json()
        agent2 = RoleAgent({
            "understand": [reply({"intent": "lookup", "fiscal_years": ["FY2025-26"]})],
            "research": [reply({"claims": []}), reply({"claims": []})],
        })
        await _runtime(make_runtime, agent2).execute(follow["run_id"], 1)
        research_prompt = json.loads(str(next(
            m for r, m, _ in agent2.calls if r == "research")[1]["content"]))
        assert research_prompt["company_id"] == acme.company_id
        assert [c["text"] for c in research_prompt["already_verified"]] == [
            "Revenue from operations was ₹2,67,021 crore in FY2025-26"]
        understand_prompt = json.loads(str(agent2.calls[0][1][1]["content"]))
        assert [m["text"] for m in understand_prompt["conversation"]][:2] == [
            "What was revenue in FY2025-26?", "Revenue was ₹2,67,021 crore [1]."]

        events = (await client.get(f"/api/v1/conversations/{conversation_id}/events")).json()
        run_ids = {e["run_id"] for e in events["events"]}
        assert run_ids == {first["run_id"], follow["run_id"]} and events["finished"]
        resumed = (await client.get(f"/api/v1/conversations/{conversation_id}/events",
                                    params={"after": events["events"][2]["id"]})).json()
        assert [e["id"] for e in resumed["events"]] == [e["id"] for e in events["events"]][3:]

        renamed = await client.patch(f"/api/v1/conversations/{conversation_id}",
                                     json={"title": "Renamed"})
        assert renamed.json()["title"] == "Renamed"
        listed = (await client.get("/api/v1/conversations")).json()["conversations"]
        assert [c["conversation_id"] for c in listed] == [conversation_id]
        assert (await client.delete(f"/api/v1/conversations/{conversation_id}")).status_code \
            == 204
        assert (await client.get(f"/api/v1/conversations/{conversation_id}")).status_code == 404


async def test_a_conversation_is_visible_only_to_its_invitee(make_client) -> None:
    async with make_client() as owner:
        conversation_id = (await owner.post("/api/v1/conversations", json={})).json()[
            "conversation_id"]
    async with make_client() as other:
        for method, path, body in [
            ("GET", f"/api/v1/conversations/{conversation_id}", None),
            ("PATCH", f"/api/v1/conversations/{conversation_id}", {"title": "mine now"}),
            ("DELETE", f"/api/v1/conversations/{conversation_id}", None),
            ("GET", f"/api/v1/conversations/{conversation_id}/messages", None),
            ("GET", f"/api/v1/conversations/{conversation_id}/events", None),
            ("POST", f"/api/v1/conversations/{conversation_id}/messages", {"message": "hi"}),
        ]:
            r = await other.request(method, path, json=body)
            assert r.status_code == 404, (method, path, r.status_code)
        assert (await other.get("/api/v1/conversations")).json()["conversations"] == []


async def test_ask_runs_the_supervisor_and_keeps_its_contract(
    make_client, make_runtime, acme, session_factory
) -> None:
    async with make_client() as client:
        r = await client.post("/ask", json={"question": f"{acme.name} revenue FY2025-26?"})
        assert r.status_code == 202
        job_id = r.json()["job_id"]
        async with session_factory() as s:
            run_id, graph = (await s.execute(sa_text(
                "SELECT id, graph FROM agent_run WHERE api_job_id = :j"), {"j": job_id})).one()
        assert graph == SUPERVISOR_GRAPH
        agent = RoleAgent({
            "understand": [reply({"intent": "lookup", "company_names": [acme.name]})],
            "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                         reply({"claims": [_revenue(acme)]})],
            "synthesize": [text("Revenue was ₹2,67,021 crore [1].")],
        })
        await _runtime(make_runtime, agent).execute(run_id, 1)
        body = (await client.get(f"/jobs/{job_id}/result")).json()
        assert {"answer", "citations", "tool_trace"} <= set(body)
        assert body["answer"].endswith("Revenue was ₹2,67,021 crore [1].")
        (cite,) = body["citations"]
        assert cite["doc_id"] == acme.doc_2026 and cite["page"] == 4
        assert body["tool_trace"][0]["tool"] == "get_financial_fact"
        assert body["claims"][0]["status"] == "verified" and body["not_verified"] == []
        run = await run_row(session_factory, run_id)
        assert run.status == "completed"


async def test_a_first_question_sent_again_ends_in_the_same_conversation_and_run(
    make_client, acme
) -> None:
    """The screen sends both requests again, with the key they had (#231)."""
    key = {"Idempotency-Key": str(uuid.uuid4())}
    async with make_client() as client:
        async def first_question() -> tuple[dict, dict]:
            made = await client.post("/api/v1/conversations", headers=key,
                                     json={"title": "ACME", "company_id": acme.company_id})
            assert made.status_code == 201, made.text
            posted = await client.post(
                f"/api/v1/conversations/{made.json()['conversation_id']}/messages",
                headers=key, json={"message": "What was revenue?"})
            assert posted.status_code == 202, posted.text
            return made.json(), posted.json()

        first, again = await first_question(), await first_question()
        listed = (await client.get("/api/v1/conversations")).json()["conversations"]
        thread = (await client.get(
            f"/api/v1/conversations/{first[0]['conversation_id']}/messages")).json()
        runs = (await client.get("/api/v1/agent-runs")).json()["runs"]
    assert again == first
    assert len(listed) == 1 and len(runs) == 1
    assert [m["role"] for m in thread["messages"]] == ["user"]
