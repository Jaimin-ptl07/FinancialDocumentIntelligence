"""The API process pins from the registry and listens for approvals (registry
R5 Task 5.1b, #121; spec sec 5.2).

The API builds ONE `LlmRegistry` at startup and LISTENs on the registry's
channel, so an approval's NOTIFY reaches it at once (its cache otherwise
lives 30 s). The extraction plan preview and a Report's extracted values use
its pin -- the pinned `extract.field` deployment and `extract_unit` prompt --
so after an `extract.field` model change approved through the gate the
preview says "re-read" where a run will re-read, and a run's fresh reads are
not marked stale."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from fdi.modules.identity.repository import UserRepository
from fdi.modules.llmops.models import LlmEvalRun, ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.services.registry.resolver import LlmRegistry, fallback_versions
from fdi.modules.llmops.services.registry.seed import seed_registry
from fdi.modules.retrieval.ports.embeddings import FakeEmbeddingClient
from fdi.modules.retrieval.ports.vector import FakeVectorStore
from fdi.platform.config import get_settings
from fdi.shared.llm.call import Operation
from fdi.workers.composition import ALL_PROMPTS
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.conftest import authenticate, job_services
from tests.integration.extraction_support import AnsweringClient, indexed_report

pytestmark = pytest.mark.integration

SCHEMAS = "/api/v1/extraction-schemas"
RUNS = "/api/v1/extractions"
REGISTRY = "/api/v1/admin/llm-registry"
OP = Operation.EXTRACT_FIELD.value
NEW_DEPLOYMENT = "gpt-next-deployment"
FIELDS = [{"name": "Revenue", "tag": "REV", "group": "pl"},
          {"name": "Other income", "tag": "OI", "group": "pl"}]
GROUPS = [{"key": "pl", "title": "Profit and Loss",
           "retrieval_query": "Revenue from operations"}]


@pytest.fixture
def fakes() -> tuple[FakeEmbeddingClient, FakeVectorStore]:
    return FakeEmbeddingClient(dim=8), FakeVectorStore()


@pytest.fixture
async def seeded(session_factory: async_sessionmaker[Any], stub_fdi_env: None
                 ) -> AsyncIterator[None]:
    """The registry as a fresh deploy leaves it; cleared afterwards so no odd
    live config reaches the next module (the tables are shared)."""

    async def clear() -> None:
        async with session_factory() as s:
            await s.execute(delete(LlmEvalRun))
            await s.execute(delete(PromptVersionRow))
            await s.execute(delete(ModelConfigRow))
            await s.commit()

    await clear()
    async with session_factory() as s:
        await seed_registry(s, get_settings(), ALL_PROMPTS, code_revision=None)
        await s.commit()
    yield
    await clear()


@pytest.fixture
async def admin(session_factory: async_sessionmaker[Any],
                invitee: tuple[str, str]) -> tuple[str, str]:
    async with session_factory() as s:
        repo = UserRepository(s)
        user = await repo.get_by_email(invitee[0])
        assert user is not None
        await repo.set_admin(user.id, admin=True)
        await s.commit()
    return invitee


@pytest.fixture
async def api(postgres_url, minio_endpoint, amqp_url, redis_url, monkeypatch, fakes):
    """`api(creds, extractor)` -> (logged-in client, app), through the real
    lifespan (so the app builds and closes its own registry)."""
    embedder, vector_store = fakes

    @asynccontextmanager
    async def _make(creds, extractor):
        for key, value in {
            "FDI_DATABASE_URL": postgres_url, "FDI_BROKER_URL": amqp_url,
            "FDI_RESULT_BACKEND": redis_url, "FDI_S3_ENDPOINT": minio_endpoint,
            "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
            "FDI_S3_BUCKET": "test-artifacts", "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
        }.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        from fdi.api.app import create_app
        from fdi.modules.extraction.dependencies import get_extractor_client
        from fdi.modules.retrieval.dependencies import get_embedder, get_vector_store

        app = create_app()
        app.dependency_overrides[get_extractor_client] = lambda: extractor
        app.dependency_overrides[get_embedder] = lambda: embedder
        app.dependency_overrides[get_vector_store] = lambda: vector_store
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            await authenticate(client, creds)
            yield client, app

    return _make


async def _listening(registry: LlmRegistry) -> None:
    deadline = time.monotonic() + 5.0
    while not registry.listening:
        assert time.monotonic() < deadline, "the API's LISTEN connection never came up"
        await asyncio.sleep(0.02)


async def _approve_new_model(client: AsyncClient) -> None:
    """An `extract.field` model change, through the admin API and the gate."""
    r = await client.put(f"{REGISTRY}/models/{OP}/draft", json={
        "deployment": NEW_DEPLOYMENT, "model": "gpt-4.1", "temperature": 0,
        "input_usd_per_mtok": 2.0, "output_usd_per_mtok": 8.0, "note": "next model"})
    assert r.status_code == 200, r.text
    r = await client.post(f"{REGISTRY}/model/{OP}/draft/approve", json={"note": "reviewed"})
    assert r.status_code == 200, r.text


async def test_the_api_builds_one_listening_registry_and_closes_it(
    api, admin, seeded
) -> None:
    async with api(admin, AnsweringClient()) as (_client, app):
        registry = app.state.llm_registry
        assert isinstance(registry, LlmRegistry)
        await _listening(registry)  # started at startup, before any request pinned
    assert not registry.listening, "closed on shutdown"


async def test_an_approval_notify_reaches_the_api_registry(api, admin, seeded) -> None:
    """Only the NOTIFY can make the API see the new model within a second:
    its cache is filled after LISTEN began, and lives 30 s."""
    async with api(admin, AnsweringClient()) as (client, app):
        registry: LlmRegistry = app.state.llm_registry
        await _listening(registry)
        before = (await registry.pin()).model(Operation.EXTRACT_FIELD)
        assert before is not None and before.deployment == get_settings().gpt_deployment
        assert registry._fresh(), "a valid cache: without a NOTIFY it would serve 30 s"

        await _approve_new_model(client)
        deadline = time.monotonic() + 1.0
        seen = before
        while time.monotonic() < deadline:
            seen = (await registry.pin()).model(Operation.EXTRACT_FIELD)
            assert seen is not None
            if seen.deployment == NEW_DEPLOYMENT:
                break
            await asyncio.sleep(0.05)
        assert seen.deployment == NEW_DEPLOYMENT


async def test_preview_and_values_follow_an_approved_model_change(
    api, admin, seeded, session_factory, store, fakes
) -> None:
    """The preview says "re-read" (model_changed) once an `extract.field`
    model change is approved, and the run that re-reads leaves no stale
    value -- the API compares reads with the pinned deployment, as the run
    that made them did, never with the client's own model id."""
    embedder, vector_store = fakes
    model = AnsweringClient()
    report = await indexed_report(session_factory, store, embedder=embedder,
                                  vector_store=vector_store)
    worker_registry = LlmRegistry(session_factory, refresh_seconds=0.0,
                                  fallback=fallback_versions(get_settings(), ALL_PROMPTS))

    async def run_and_work(client: AsyncClient, body: dict[str, object]) -> None:
        from fdi.modules.jobs import execute_job

        r = await client.post(RUNS, json=body)
        assert r.status_code == 202, r.text
        await execute_job(r.json()["job_id"], job_services(
            session_factory, store, extractor_client=model, embedder=embedder,
            vector_store=vector_store, llm_registry=worker_registry))

    async def stale(client: AsyncClient, schema_id: str) -> set[bool]:
        r = await client.get(f"/api/v1/reports/{report}/extracted-values",
                             params={"schema_id": schema_id})
        assert r.status_code == 200, r.text
        return {v["stale"] for v in r.json()["rows"][0]["values"] if v["read_id"]}

    async with api(admin, model) as (client, app):
        await _listening(app.state.llm_registry)
        schema = (await client.post(SCHEMAS, json={"name": "Registry pin"})).json()
        draft = (await client.get(f"{SCHEMAS}/{schema['id']}/draft")).json()
        put = await client.put(f"{SCHEMAS}/{schema['id']}/draft", json={
            "revision": draft["revision"], "fields": draft["fields"] + FIELDS,
            "groups": draft["groups"] + GROUPS})
        assert put.status_code == 200, put.text
        pub = await client.post(f"{SCHEMAS}/{schema['id']}/draft/publish",
                                json={"revision": put.json()["revision"], "notes": "v1"})
        assert pub.status_code == 201, pub.text
        body = {"schema_id": schema["id"], "report_ids": [report]}

        await run_and_work(client, body)
        plan_before = (await client.post(f"{RUNS}/plan", json=body)).json()
        stale_before = await stale(client, schema["id"])

        await _approve_new_model(client)
        plan_after: dict[str, Any] = {}
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:  # the NOTIFY, not the 30 s refresh
            plan_after = (await client.post(f"{RUNS}/plan", json=body)).json()
            if plan_after["to_extract"]:
                break
            await asyncio.sleep(0.05)
        stale_after_change = await stale(client, schema["id"])

        await run_and_work(client, body)
        plan_rerun = (await client.post(f"{RUNS}/plan", json=body)).json()
        stale_after_rerun = await stale(client, schema["id"])

    assert plan_before["to_extract"] == 0, plan_before
    assert stale_before == {False}
    assert {c["reason"] for c in plan_after["cells"] if c["action"] == "extract"} == {
        "model_changed"}, plan_after
    assert plan_after["to_extract"] == len(FIELDS)
    assert stale_after_change == {True}, "reads made with the old model are stale"
    assert plan_rerun["to_extract"] == 0, plan_rerun
    assert stale_after_rerun == {False}, "the run's fresh reads are not stale"
