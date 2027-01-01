"""`/api/v1/research`, saved results and `/api/v1/research-reports` over HTTP
(S8): save a Conversation as a Research session and reopen it, extend it with a
follow-up that starts from its Findings, generate a Research report from it
and export it -- and none of it is visible to another Invitee."""

import json
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text as sa_text

from fdi.core.config import get_settings
from fdi.modules.research.services.reports import RESEARCH_REPORT_GRAPH, ResearchReportGraph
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
            # The runtime fixture's bucket: exports it writes are what the API serves.
            "FDI_S3_BUCKET": "test-artifacts",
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
        from httpx import ASGITransport, AsyncClient

        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            await authenticate(client, (email, INVITEE_PASSWORD))
            client.user_id = uid  # type: ignore[attr-defined]
            yield client

    return _make


def _runtime(make_runtime, agent):  # type: ignore[no-untyped-def]
    return make_runtime(agent, graphs={SUPERVISOR_GRAPH: SupervisorGraph(),
                                       RESEARCH_REPORT_GRAPH: ResearchReportGraph()})


def _revenue(acme: Acme) -> dict[str, object]:
    return {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
            "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
            "unit": "crore"}


def _pat(acme: Acme) -> dict[str, object]:
    return {"text": "Profit after tax was ₹49,454 crore in FY2025-26", "kind": "figure",
            "evidence_ids": [acme.fact("PATR")], "concept": "PATR",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "49,454",
            "unit": "crore"}


async def _answered_conversation(client, make_runtime, acme: Acme) -> str:  # type: ignore[no-untyped-def]
    conversation_id = (await client.post("/api/v1/conversations", json={
        "title": "ACME FY26", "company_id": acme.company_id})).json()["conversation_id"]
    posted = (await client.post(f"/api/v1/conversations/{conversation_id}/messages",
                                json={"message": "What was revenue in FY2025-26?"})).json()
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "fiscal_years": ["FY2025-26"]})],
        "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                     reply({"claims": [_revenue(acme)]})],
        "synthesize": [text("Revenue was ₹2,67,021 crore [1].")],
    })
    assert await _runtime(make_runtime, agent).execute(posted["run_id"], 1) == "completed"
    return str(conversation_id)


async def test_a_conversation_saved_as_a_session_is_reopened_and_extended(
    make_client, make_runtime, acme, session_factory
) -> None:
    async with make_client() as client:
        conversation_id = await _answered_conversation(client, make_runtime, acme)
        r = await client.post("/api/v1/research", json={
            "title": "ACME FY26 research", "conversation_id": conversation_id})
        assert r.status_code == 201, r.text
        session = r.json()
        session_id = session["research_session_id"]
        assert session["company_id"] == acme.company_id
        assert session["conversation_id"] == conversation_id

        (finding,) = (await client.get(f"/api/v1/research/{session_id}/findings")).json()[
            "findings"]
        assert finding["status"] == "verified" and finding["type"] == "figures"
        assert finding["title"] == "What was revenue in FY2025-26?"
        assert finding["claims"][0]["value"] == "2,67,021"
        one = await client.get(f"/api/v1/research/{session_id}/findings/{finding['finding_id']}")
        assert one.status_code == 200
        (snap,) = (await client.get(f"/api/v1/research/{session_id}/evidence")).json()["evidence"]
        assert snap["found"] and snap["page"] == 4 and snap["doc_id"] == acme.doc_2026
        assert snap["report_version"] == 2 and "Revenue" in snap["content"]

        listed = (await client.get(f"/api/v1/companies/{acme.company_id}/research")).json()
        assert [s["research_session_id"] for s in listed["sessions"]] == [session_id]
        again = await client.post("/api/v1/research", json={
            "title": "twice", "conversation_id": conversation_id})
        assert again.status_code == 422  # one session per Conversation

        # Extend: a follow-up starts from the session's Findings, saves into it.
        posted, again = [await client.post(
            f"/api/v1/research/{session_id}/messages", headers={"Idempotency-Key": session_id},
            json={"message": "And profit after tax?"}) for _ in range(2)]
        assert posted.status_code == 202, posted.text
        follow = posted.json()
        assert (again.status_code, again.json()) == (202, follow), "it was sent again"
        assert follow["conversation_id"] == conversation_id
        run = await run_row(session_factory, follow["run_id"])
        assert run.research_session_id == session_id
        agent = RoleAgent({
            "understand": [reply({"intent": "lookup", "fiscal_years": ["FY2025-26"]})],
            "research": [call("get_financial_fact", concept="PATR", fiscal_year="FY2025-26"),
                         reply({"claims": [_pat(acme)]})],
            "synthesize": [text("Profit after tax was ₹49,454 crore [1].")],
        })
        assert await _runtime(make_runtime, agent).execute(follow["run_id"], 1) == "completed"
        research_prompt = json.loads(str(next(
            m for r, m, _ in agent.calls if r == "research")[1]["content"]))
        assert "2,67,021" in json.dumps(research_prompt["already_verified"], ensure_ascii=False)
        findings = (await client.get(f"/api/v1/research/{session_id}/findings")).json()[
            "findings"]
        assert len(findings) == 2 and findings[1]["run_id"] == follow["run_id"]

        renamed = await client.patch(f"/api/v1/research/{session_id}",
                                     json={"title": "Renamed", "status": "archived"})
        assert renamed.json()["title"] == "Renamed" and renamed.json()["status"] == "archived"


async def test_a_research_report_is_generated_exported_and_private(
    make_client, make_runtime, acme, store
) -> None:
    async with make_client() as owner:
        conversation_id = await _answered_conversation(owner, make_runtime, acme)
        session_id = (await owner.post("/api/v1/research", json={
            "title": "ACME", "conversation_id": conversation_id})).json()["research_session_id"]

        refused = await owner.post("/api/v1/research-reports", json={
            "research_session_id": session_id, "kind": "custom"})
        assert refused.status_code == 422  # a custom report needs instructions
        r, again = [await owner.post(
            "/api/v1/research-reports", headers={"Idempotency-Key": session_id},
            json={"research_session_id": session_id, "kind": "financial_analysis"})
            for _ in range(2)]
        assert r.status_code == 202, r.text
        accepted = r.json()
        assert (again.status_code, again.json()) == (202, accepted), "it was sent again"
        report_id = accepted["research_report_id"]
        pending = (await owner.get(f"/api/v1/research-reports/{report_id}")).json()
        assert pending["status"] == "generating" and pending["body"] is None
        assert (await owner.get(f"/api/v1/research-reports/{report_id}/export")).status_code \
            == 409

        agent = RoleAgent({"reporting": [text(json.dumps({
            "title": "ACME FY2025-26", "sections": [{"heading": "Revenue", "paragraphs": [
                {"text": "Revenue from operations was ₹2,67,021 crore [1].",
                 "claims": [1]}]}]}))]})
        assert await _runtime(make_runtime, agent).execute(accepted["run_id"], 1) \
            == "completed"
        ready = (await owner.get(f"/api/v1/research-reports/{report_id}")).json()
        assert ready["status"] == "ready" and ready["formats"] == ["html", "markdown"]
        assert ready["body"]["claims"][0]["citations"][0]["page"] == 4
        job = (await owner.get(f"/jobs/{accepted['job_id']}")).json()
        assert job["status"] == "succeeded"

        export = (await owner.get(f"/api/v1/research-reports/{report_id}/export",
                                  params={"format": "html"})).json()
        assert export["object_key"].endswith("report.html") and export["url"].startswith("http")
        md = await owner.get(f"/api/v1/research-reports/{report_id}/export",
                             params={"format": "markdown", "download": "true"})
        assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
        assert "2,67,021" in md.text and "page 4" in md.text
        listed = (await owner.get("/api/v1/research-reports",
                                  params={"research_session_id": session_id})).json()
        assert [x["research_report_id"] for x in listed["reports"]] == [report_id]

    async with make_client() as other:
        for path in (f"/api/v1/research/{session_id}", f"/api/v1/research/{session_id}/findings",
                     f"/api/v1/research/{session_id}/evidence",
                     f"/api/v1/research/{session_id}/results",
                     f"/api/v1/research-reports/{report_id}",
                     f"/api/v1/research-reports/{report_id}/export"):
            assert (await other.get(path)).status_code == 404, path
        for method, path, body in (
            ("PATCH", f"/api/v1/research/{session_id}", {"title": "mine"}),
            ("DELETE", f"/api/v1/research/{session_id}", None),
            ("POST", f"/api/v1/research/{session_id}/messages", {"message": "hi"}),
            ("POST", "/api/v1/research-reports", {"research_session_id": session_id}),
        ):
            assert (await other.request(method, path, json=body)).status_code == 404, path
        assert (await other.get("/api/v1/research")).json()["sessions"] == []
        assert (await other.get("/api/v1/research-reports")).json()["reports"] == []


async def test_saved_results_are_served_only_to_their_owner(
    make_client, make_runtime, acme, session_factory
) -> None:
    async with make_client() as owner:
        session_id = (await owner.post("/api/v1/research", json={
            "title": "ACME margins", "company_id": acme.company_id})).json()[
            "research_session_id"]
        from fdi.core.config import get_settings as settings
        from fdi.modules.agents.runtime.runs import AgentRunService
        from fdi.modules.research.graphs import budget_from_settings

        async with session_factory() as s:
            submitted = await AgentRunService.submit(
                s, SupervisorGraph(), user_id=owner.user_id, request="ACME PAT margin",
                params={}, base_budget=budget_from_settings(settings()),
                correlation_id="c", research_session_id=session_id,
                company_id=acme.company_id)
            await s.commit()
        agent = RoleAgent({
            "understand": [reply({"intent": "investigation", "company_names": [acme.name],
                                  "fiscal_years": ["FY2025-26"]})],
            "plan": [reply({"tasks": [{"key": "t1", "specialist": "analytics",
                                       "description": "PAT margin FY2025-26"}]})],
            "analytics": [call("calculate_metric", metric="pat_margin",
                               fiscal_years=["FY2025-26"]),
                          reply({"claims": []})],
            "research": [reply({"claims": []})],
        })
        assert await _runtime(make_runtime, agent).execute(submitted.run_id, 1) in (
            "completed", "completed_partial")
        results = (await owner.get(f"/api/v1/research/{session_id}/results")).json()
        (saved,) = results["analytics"]
        assert saved["metric"] == "pat_margin" and saved["fiscal_year"] == "FY2025-26"
        one = await owner.get(f"/api/v1/analytics/results/{saved['analytics_result_id']}")
        assert one.status_code == 200 and one.json()["formula"]
    async with make_client() as other:
        assert (await other.get(
            f"/api/v1/analytics/results/{saved['analytics_result_id']}")).status_code == 404
