"""Cross-Invitee isolation, GENERATED from the API's route table (S10, story 6):
every route that names a per-Invitee resource -- Agent runs and their
events, Conversations, Research sessions and their Findings, Research
reports, Workspaces, jobs -- is called by ANOTHER Invitee with the owner's
ids, and answers 404 (never 403 or 409, which would confirm the resource
exists), changing nothing. A new route with a path parameter this suite does
not know fails it until it is classified here.

Public resources (Companies, Reports, Financial facts, Evidence, schemas to
read) are shared by design (#16, ADR-0004) and are not probed. Admin-only
routes (`ADMIN_ONLY`, by path prefix: the model registry, Batches) name no
per-Invitee resource -- they answer 403 to every non-admin, which their own
suite checks route by route -- so they are not probed either; each one
skipped must really depend on `require_admin`, so a per-Invitee route
misplaced under such a prefix cannot hide there. What an agent
can reach through TOOL arguments is tests/integration/agents/runtime/
test_tool_security.py."""

from __future__ import annotations

import re
import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from fdi.core.config import get_settings
from fdi.modules.identity.dependencies import require_admin
from fdi.modules.jobs import JobRepository
from fdi.modules.research.repository import ResearchRepository
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.agents.runtime.conftest import RecordingAgent, new_user, submit_run
from tests.integration.conftest import INVITEE_PASSWORD, authenticate

pytestmark = pytest.mark.integration

# Path parameters that name SHARED resources: never probed (design #16).
PUBLIC_PARAMS = frozenset({"company_id", "doc_id", "doc_key", "evidence_id", "concept",
                           "stage", "name", "version", "read_id", "schema_id", "field_id",
                           "identifier_id", "fiscal_year"})
# Per-Invitee path parameters covered by another suite, with where.
COVERED_ELSEWHERE = {
    ("/api/v1/extractions/", "run_id"): "tests/integration/extraction/test_extractions_api.py",
    ("/api/v1/analytics/results/", "result_id"):
        "tests/integration/agents/runtime/test_research_api.py",
    ("/api/v1/comparisons/results/", "result_id"):
        "tests/integration/agents/runtime/test_research_api.py",
}
# Admin-only path prefixes, with the suite that checks every route under them
# answers 403 to a non-admin. Each route skipped here must depend on
# `fdi.modules.identity.dependencies.require_admin` (asserted below).
ADMIN_ONLY = {
    "/api/v1/admin/llm-registry/":
        "tests/integration/test_llm_registry_api.py::test_non_admin_gets_403_everywhere",
    "/api/v1/batches/":
        "tests/integration/documents/test_batches.py::test_batches_are_for_admins",
} | dict.fromkeys(
    ("/docs/{doc_id}/reprocess", "/documents/{doc_id}/ocr", "/documents/{doc_id}/semantic",
     "/documents/{doc_id}/embedding", "/documents/{doc_id}/graph_load"),
    "tests/integration/test_api.py::test_only_an_admin_starts_a_step_by_its_name")
# A body each mutating route accepts, so the ownership check -- not request
# validation -- is what answers.
BODIES: dict[tuple[str, str], object] = {
    ("PATCH", "/api/v1/conversations/{conversation_id}"): {"title": "mine now"},
    ("POST", "/api/v1/conversations/{conversation_id}/messages"): {"message": "hello"},
    ("PATCH", "/api/v1/research/{session_id}"): {"title": "mine now"},
    ("POST", "/api/v1/research/{session_id}/messages"): {"message": "hello"},
    ("PATCH", "/api/v1/workspaces/{workspace_id}"): {"name": "mine now"},
    ("POST", "/api/v1/agent-runs/{run_id}/approvals/{approval_id}"): {"decision": "approve"},
}
_PARAM = re.compile(r"{([a-z_]+)}")


@pytest.fixture
async def make_client(postgres_url, minio_endpoint, amqp_url, redis_url, monkeypatch,
                      session_factory, _checkpoints):
    @asynccontextmanager
    async def _make(user_id: str):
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

        async with session_factory() as s:
            email = (await s.execute(text("SELECT email FROM app_user WHERE id = :id"),
                                     {"id": user_id})).scalar_one()
        app = create_app()
        app.dependency_overrides[get_agent_client] = lambda: RecordingAgent([])
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            await authenticate(client, (email, INVITEE_PASSWORD))
            client.app = app  # type: ignore[attr-defined]
            yield client

    return _make


async def _owned(session_factory, owner: str, client: AsyncClient) -> dict[str, str]:  # type: ignore[no-untyped-def]
    """One of every per-Invitee resource, owned by `owner`, by param name."""
    run_id = await submit_run(session_factory, owner, "mine")
    conversation = (await client.post("/api/v1/conversations", json={"title": "mine"})).json()
    workspace = (await client.post("/api/v1/workspaces", json={"name": "mine"})).json()
    async with session_factory() as s:
        repo = ResearchRepository(s)
        session = await repo.create(user_id=owner, title="mine")
        await repo.add_finding(session_id=session.id, finding_key="k", run_id=None, title="t",
                               description="d", type_="figures", status="verified",
                               claims=[], concepts=[], fiscal_years=[], evidence_ids=[])
        report = await repo.create_report(session_id=session.id, user_id=owner, kind="custom",
                                          title="mine", instructions="x")
        job_id = str(uuid.uuid4())
        await JobRepository(s).create(job_id=job_id, user_id=owner, kind="ask",
                                      params={}, correlation_id=str(uuid.uuid4()))
        finding_id = (await s.execute(text(
            "SELECT id FROM research_finding WHERE session_id = :s"), {"s": session.id})
        ).scalar_one()
        approval_id = str(uuid.uuid4())
        await s.execute(text(
            "INSERT INTO agent_approval (id, run_id, tool_call_key, action, arguments_summary, "
            "status) VALUES (:id, :r, 'k', 'run_extraction', '', 'pending')"),
            {"id": approval_id, "r": run_id})
        # UX7 (#88): an Audit event is its actor's own (creating the
        # Workspace above wrote one).
        event_id = (await s.execute(text(
            "SELECT id FROM audit_event WHERE user_id = :u LIMIT 1"), {"u": owner})
        ).scalar_one()
        await s.commit()
    return {"run_id": run_id, "conversation_id": conversation["conversation_id"],
            "workspace_id": workspace["id"], "session_id": session.id,
            "report_id": report.id, "finding_id": finding_id, "job_id": job_id,
            "approval_id": approval_id, "event_id": event_id}


def _calls(dependant: Dependant) -> set[object]:
    """Every dependency callable under `dependant`, transitively."""
    out: set[object] = set()
    for dep in dependant.dependencies:
        out.add(dep.call)
        out |= _calls(dep)
    return out


def _admin_gated(app: object) -> set[tuple[str, str]]:
    """(METHOD, path) of every route that depends on `require_admin`."""
    gated = set()
    for route in iter_route_contexts(app.routes):  # type: ignore[attr-defined]
        dependant = getattr(route, "dependant", None)
        if dependant is not None and require_admin in _calls(dependant):
            gated |= {(m, route.path) for m in (route.methods or set())}
    return gated


def _probes(app: object) -> list[tuple[str, str, list[str]]]:
    """(method, path template, per-Invitee params) of every route that names
    a per-Invitee resource, from the app's own route table (its OpenAPI
    document, built but never served); a param nobody has classified fails
    the test."""
    out = []
    gated = _admin_gated(app)
    for path, operations in app.openapi()["paths"].items():  # type: ignore[attr-defined]
        if any(path.startswith(prefix) for prefix in ADMIN_ONLY):
            ungated = [m.upper() for m in operations if (m.upper(), path) not in gated]
            assert not ungated, (f"{ungated} {path} is under an ADMIN_ONLY prefix but "
                                 "does not depend on require_admin")
            continue
        params = _PARAM.findall(path)
        private = [p for p in params if p not in PUBLIC_PARAMS]
        if not private:
            continue
        if any(path.startswith(prefix) and param in private
               for (prefix, param) in COVERED_ELSEWHERE):
            continue
        for method in sorted(operations):
            out.append((method.upper(), path, private))
    return out


async def test_every_per_invitee_route_is_404_to_another_invitee(make_client, session_factory
                                                                  ) -> None:
    owner, other = await new_user(session_factory), await new_user(session_factory)
    async with make_client(owner) as owner_client:
        ids = await _owned(session_factory, owner, owner_client)
    async with make_client(other) as client:
        probes = _probes(client.app)  # type: ignore[attr-defined]
        unknown = sorted({p for _, _, ps in probes for p in ps} - set(ids))
        assert not unknown, f"classify these path params in test_isolation.py: {unknown}"
        assert len(probes) >= 25
        for method, template, _ in probes:
            path = _PARAM.sub(lambda m: ids.get(m.group(1), str(uuid.uuid4())), template)
            body = BODIES.get((method, template))
            r = await client.request(method, path, json=body if body is not None else None)
            allowed = {404} if body is not None or method in ("GET", "DELETE") else {404, 422}
            assert r.status_code in allowed, (method, template, r.status_code, r.text[:200])
        # Their lists never show the owner's resources.
        for listing in ("/api/v1/agent-runs", "/api/v1/conversations", "/api/v1/research",
                        "/api/v1/research-reports", "/api/v1/workspaces", "/jobs"):
            body = (await client.get(listing)).text
            assert not any(v in body for v in ids.values()), listing

    # And nothing the other Invitee did changed the owner's resources.
    async with session_factory() as s:
        title = (await s.execute(text("SELECT title FROM conversation WHERE id = :id"),
                                 {"id": ids["conversation_id"]})).scalar_one()
        status = (await s.execute(text("SELECT status FROM agent_run WHERE id = :id"),
                                  {"id": ids["run_id"]})).scalar_one()
        approval = (await s.execute(text("SELECT status FROM agent_approval WHERE id = :id"),
                                    {"id": ids["approval_id"]})).scalar_one()
    assert (title, status, approval) == ("mine", "queued", "pending")
