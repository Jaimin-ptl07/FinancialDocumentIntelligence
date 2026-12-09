"""Research chat over HTTP (UX3, #84, ADR-0019): the answer streams as
`answer.delta` events cut from the policy-passed text and is replaced by the
stored message on `answer.completed`; a Conversation can be about several
Companies and the supervisor and its tools stay inside them; the list
searches, filters by Company and pages; a first question titles an untitled
Conversation."""

import json
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text as sa_text

from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.platform.config import get_settings
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.agents.runtime.conftest import new_user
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
async def beta(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store, name="BETA")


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


def _runtime(make_runtime, agent):  # type: ignore[no-untyped-def]
    return make_runtime(agent, graphs={SUPERVISOR_GRAPH: SupervisorGraph()})


def _revenue(company: Acme, *, with_company: bool = True) -> dict[str, object]:
    claim: dict[str, object] = {
        "text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
        "kind": "figure", "evidence_ids": [company.fact("RFOGRS")], "concept": "RFOGRS",
        "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
        "unit": "crore"}
    if with_company:
        claim["company_id"] = company.company_id
    return claim


LONG_ANSWER = ("Revenue was ₹2,67,021 crore [1]. " + "The Report explains the drivers. " * 30)


async def _audit_rows(session_factory, conversation_id: str) -> list[tuple[str, dict]]:
    async with session_factory() as s:
        rows = (await s.execute(sa_text(
            "SELECT action, details FROM audit_event WHERE subject_id = :id "
            "ORDER BY occurred_at"), {"id": conversation_id})).all()
    return [(a, d) for a, d in rows]


async def test_the_answer_streams_from_policy_passed_text_and_completes_with_the_message(
    make_client, make_runtime, acme, session_factory
) -> None:
    async with make_client() as client:
        conversation = (await client.post("/api/v1/conversations",
                                          json={"company_ids": [acme.company_id]})).json()
        assert conversation["title"] == "New conversation"
        assert conversation["company_ids"] == [acme.company_id]
        cid = conversation["conversation_id"]
        posted = (await client.post(f"/api/v1/conversations/{cid}/messages",
                                    json={"message": "What was revenue in FY2025-26?"})).json()
        # The first question titles a Conversation started without one.
        assert posted["title"] == "What was revenue in FY2025-26?"
        assert (await client.get(f"/api/v1/conversations/{cid}")).json()["title"] \
            == "What was revenue in FY2025-26?"
        agent = RoleAgent({
            "understand": [reply({"intent": "lookup", "fiscal_years": ["FY2025-26"]})],
            "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                         reply({"claims": [_revenue(acme)]})],
            # A figure no verified Claim holds: the policy must replace the text
            # BEFORE any of it is streamed.
            "synthesize": [text(LONG_ANSWER + " Margins were 99,999 crore.")],
        })
        assert await _runtime(make_runtime, agent).execute(posted["run_id"], 1) == "completed"

        async with session_factory() as s:
            rows = await AgentRunRepository(s).events(posted["run_id"])
        deltas = [r for r in rows if r.type == "answer.delta"]
        (completed,) = [r for r in rows if r.type == "answer.completed"]
        assert deltas, "the answer was not streamed"
        assert len({d.payload["answer_id"] for d in deltas}) == 1
        assert [d.payload["index"] for d in deltas] == list(range(len(deltas)))
        assert all(d.payload["count"] == len(deltas) for d in deltas)
        streamed = "".join(str(d.payload["text"]) for d in deltas)
        assert "99,999" not in streamed  # never streamed, never stored
        seqs = [r.seq for r in rows]
        assert max(d.seq for d in deltas) < completed.seq < seqs[-1] + 1

        thread = (await client.get(f"/api/v1/conversations/{cid}/messages")).json()
        answer = thread["messages"][-1]
        assert answer["role"] == "assistant" and answer["text"] == streamed
        assert completed.payload["message_id"] == answer["message_id"]
        assert completed.payload["verified"] == 1

        # A finished run replays without its deltas: the completed event
        # carries the stored message, Claims and citations included.
        page = (await client.get(f"/api/v1/conversations/{cid}/events")).json()
        types = [e["type"] for e in page["events"]]
        assert "answer.delta" not in types and "answer.completed" in types
        done = next(e for e in page["events"] if e["type"] == "answer.completed")
        assert done["payload"]["message"]["message_id"] == answer["message_id"]
        assert done["payload"]["message"]["claims"][0]["status"] == "verified"
        assert done["payload"]["message"]["citations"][0]["doc_id"] == acme.doc_2026

        actions = [a for a, _ in await _audit_rows(session_factory, cid)]
        assert actions == ["conversation.created", "conversation.message_posted"]
        details = (await _audit_rows(session_factory, cid))[1][1]
        assert details["auto_title"] == "What was revenue in FY2025-26?"


async def test_a_two_company_conversation_answers_across_both_and_stays_inside_them(
    make_client, make_runtime, acme, beta, session_factory, store
) -> None:
    other = await seed_acme(session_factory, store, name="GAMMA")
    async with make_client() as client:
        r = await client.post("/api/v1/conversations", json={
            "title": "ACME vs BETA", "company_ids": [acme.company_id, beta.company_id]})
        assert r.status_code == 201, r.text
        cid = r.json()["conversation_id"]
        assert r.json()["company_id"] == acme.company_id  # the single-Company form
        posted = (await client.post(f"/api/v1/conversations/{cid}/messages",
                                    json={"message": "Compare revenue in FY2025-26"})).json()
        assert posted["title"] is None  # named by the Invitee: kept
        agent = RoleAgent({
            "understand": [reply({"intent": "lookup", "fiscal_years": ["FY2025-26"]})],
            "research": [
                call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26",
                     company_id=acme.company_id, call_id="a"),
                call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26",
                     company_id=other.company_id, call_id="g"),
                call("search_company_documents", query="revenue", call_id="s"),
                # The second Claim names no Company: its Evidence's Report does.
                reply({"claims": [_revenue(acme), _revenue(beta, with_company=False)]}),
            ],
            "synthesize": [text("ACME's revenue was ₹2,67,021 crore [1]; BETA's was "
                                "₹2,67,021 crore [2].")],
        })
        assert await _runtime(make_runtime, agent).execute(posted["run_id"], 1) == "completed"

        research = [m for role, m, _ in agent.calls if role == "research"]
        intro = json.loads(str(research[0][1]["content"]))
        assert intro["company_id"] is None
        assert {c["company_id"] for c in intro["companies"]} == {acme.company_id,
                                                                  beta.company_id}
        assert {r["company_id"] for r in intro["reports"]} == {acme.company_id,
                                                               beta.company_id}
        async with session_factory() as s:
            calls = {i.tool_call_id: i for i in await AgentRunRepository(s).invocations(
                posted["run_id"])}
        assert calls["a"].status == "completed"
        # GAMMA is outside the Conversation's scope: refused, nothing read.
        assert calls["g"].status == "failed" and calls["g"].error == "outside_scope"
        # A search naming no Company reads only the scope's Reports.
        assert calls["s"].status == "completed", calls["s"].error
        searched = {str(x["evidence_id"]).split(":", 1)[0]
                    for x in calls["s"].result.get("evidence", [])}
        assert not searched & {other.doc_2026, other.doc_2025}

        thread = (await client.get(f"/api/v1/conversations/{cid}/messages")).json()
        answer = thread["messages"][-1]
        statuses = {c["company_id"]: c["status"] for c in answer["claims"]}
        assert statuses == {acme.company_id: "verified", beta.company_id: "verified"}
        assert {c["doc_id"] for c in answer["citations"]} == {acme.doc_2026, beta.doc_2026}
        assert answer["scope"]["company_ids"] == [acme.company_id, beta.company_id]
        question = thread["messages"][0]
        assert question["scope"]["company_ids"] == [acme.company_id, beta.company_id]

        # Naming a Company outside the scope asks to widen it, never guesses.
        posted2 = (await client.post(f"/api/v1/conversations/{cid}/messages",
                                     json={"message": f"And {other.name}?"})).json()
        agent2 = RoleAgent({"understand": [reply({"intent": "lookup",
                                                  "company_names": [other.name]})]})
        await _runtime(make_runtime, agent2).execute(posted2["run_id"], 1)
        thread = (await client.get(f"/api/v1/conversations/{cid}/messages")).json()
        last = thread["messages"][-1]
        assert last["kind"] == "clarification" and "outside this conversation's scope" \
            in last["text"]


async def test_the_list_searches_filters_by_company_pages_and_rescoping_is_audited(
    make_client, acme, beta, session_factory
) -> None:
    async with make_client() as client:
        ids = []
        for i, body in enumerate([
            {"title": "Margins at ACME", "company_ids": [acme.company_id]},
            {"title": "Peer view", "company_ids": [acme.company_id, beta.company_id]},
            {"title": "BETA only", "company_id": beta.company_id},
            {"title": "Everything"},
        ]):
            r = await client.post("/api/v1/conversations", json=body)
            assert r.status_code == 201, (i, r.text)
            ids.append(r.json()["conversation_id"])
        # Newest first.
        listed = (await client.get("/api/v1/conversations")).json()
        assert [c["conversation_id"] for c in listed["conversations"]] == ids[::-1]
        assert listed["next_cursor"] is None

        by_acme = (await client.get("/api/v1/conversations",
                                    params={"company_id": acme.company_id})).json()
        assert {c["conversation_id"] for c in by_acme["conversations"]} == {ids[0], ids[1]}
        by_beta = (await client.get("/api/v1/conversations",
                                    params={"company_id": beta.company_id})).json()
        assert {c["conversation_id"] for c in by_beta["conversations"]} == {ids[1], ids[2]}

        found = (await client.get("/api/v1/conversations", params={"q": "margins"})).json()
        assert [c["conversation_id"] for c in found["conversations"]] == [ids[0]]
        assert (await client.get("/api/v1/conversations",
                                 params={"q": "100%_"})).json()["conversations"] == []

        page1 = (await client.get("/api/v1/conversations", params={"limit": 3})).json()
        assert len(page1["conversations"]) == 3 and page1["next_cursor"]
        page2 = (await client.get("/api/v1/conversations",
                                  params={"limit": 3, "cursor": page1["next_cursor"]})).json()
        assert [c["conversation_id"] for c in page1["conversations"] + page2["conversations"]] \
            == ids[::-1]
        assert page2["next_cursor"] is None
        assert (await client.get("/api/v1/conversations",
                                 params={"cursor": "forged"})).status_code == 422

        r = await client.patch(f"/api/v1/conversations/{ids[3]}",
                               json={"company_ids": [beta.company_id]})
        assert r.status_code == 200 and r.json()["company_ids"] == [beta.company_id]
        assert r.json()["company_id"] == beta.company_id
        assert (await client.patch(f"/api/v1/conversations/{ids[3]}",
                                   json={"company_ids": ["no-such-company"]})).status_code == 422
        assert (await client.patch(f"/api/v1/conversations/{ids[3]}",
                                   json={})).status_code == 422
        r = await client.patch(f"/api/v1/conversations/{ids[3]}", json={"company_ids": []})
        assert r.json()["company_ids"] == [] and r.json()["company_id"] is None
        assert (await client.patch(f"/api/v1/conversations/{ids[3]}",
                                   json={"title": "Renamed"})).json()["title"] == "Renamed"
        actions = [a for a, _ in await _audit_rows(session_factory, ids[3])]
        assert actions == ["conversation.created", "conversation.scope_changed",
                           "conversation.scope_changed", "conversation.renamed"]

    async with make_client() as stranger:
        assert (await stranger.get("/api/v1/conversations",
                                   params={"company_id": acme.company_id})).json()[
            "conversations"] == []
