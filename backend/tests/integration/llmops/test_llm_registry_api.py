"""The registry's admin API, `/api/v1/admin/llm-registry` (registry R5 Task
5.1, #121; spec docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md
sec 5.5 to 5.8) through the real app against real PostgreSQL.

Admin only: every route answers 403 to an Invitee who is not an admin. A
prompt draft's text is refused (422, never stored) when empty, whitespace or
over 100,000 characters. A model draft without prices takes the known list
prices (and says as of when); an unknown model must be priced. Every change
is an Audit event on the `registry` path. `FDI_ENV=prod` refuses drafting,
evals, approval and discard (409) but allows rollback.

The registry tables are shared with other modules, so each test seeds them."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.api.middleware import HEADER
from fdi.core.config import get_settings
from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.identity.repository import UserRepository
from fdi.modules.llmops.domain.gate import ABANDONED, EVAL_DEADLINE_SECONDS
from fdi.modules.llmops.domain.model_prices import PRICES_AS_OF
from fdi.modules.llmops.models import LlmEvalRun, ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.modules.llmops.services.gate import PROD_REFUSAL
from fdi.modules.llmops.services.seed import seed_registry
from fdi.modules.usage.models import LlmUsageEvent
from fdi.workers.composition import ALL_PROMPTS

pytestmark = pytest.mark.integration

BASE = "/api/v1/admin/llm-registry"
MAX_TEXT = 100_000


@pytest.fixture
async def session_factory(
    migrated_engine: AsyncEngine, stub_fdi_env: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """The registry as a fresh deploy leaves it: every code prompt live, every
    operation's model config v1 live, no eval runs."""
    factory = make_session_factory(migrated_engine)

    async def clear() -> None:
        async with factory() as s:
            await s.execute(delete(LlmEvalRun))
            await s.execute(delete(PromptVersionRow))
            await s.execute(delete(ModelConfigRow))
            await s.commit()

    await clear()
    async with factory() as s:
        await seed_registry(s, get_settings(), ALL_PROMPTS, code_revision=None)
        await s.commit()
    yield factory
    await clear()  # leave no odd live config or queued eval for the next module


@pytest.fixture
async def admin(session_factory: async_sessionmaker[AsyncSession],
                invitee: tuple[str, str]) -> tuple[str, str]:
    async with session_factory() as s:
        repo = UserRepository(s)
        user = await repo.get_by_email(invitee[0])
        assert user is not None
        await repo.set_admin(user.id, admin=True)
        await s.commit()
    return invitee


async def _draft(factory: async_sessionmaker[AsyncSession], name: str) -> PromptVersionRow | None:
    async with factory() as s:
        return await LlmRegistryRepository(s).draft_prompt(name)


async def _live_prompt(factory: async_sessionmaker[AsyncSession], name: str) -> PromptVersionRow:
    async with factory() as s:
        return (await LlmRegistryRepository(s).live_prompts())[name]


async def _registry_events(factory: async_sessionmaker[AsyncSession],
                           creds: tuple[str, str]) -> list[AuditEventRow]:
    """`creds`' registry Audit events (the table is append-only and shared)."""
    async with factory() as s:
        user = await UserRepository(s).get_by_email(creds[0])
        assert user is not None
        return list((await s.scalars(
            select(AuditEventRow).where(AuditEventRow.action.like("llm_registry.%"),
                                        AuditEventRow.user_id == user.id)
            .order_by(AuditEventRow.occurred_at))).all())


def _operation(body: list[dict[str, object]], op: str) -> dict[str, object]:
    return next(o for o in body if o["operation"] == op)


# --------------------------------------------------------------------------
# Admin only
# --------------------------------------------------------------------------

ROUTES: list[tuple[str, str, dict[str, object] | None]] = [
    ("GET", "/context", None),
    ("GET", "/operations", None),
    ("GET", "/prompts/{name}", None),
    ("GET", "/prompts/{name}/versions/{version}", None),
    ("PUT", "/prompts/{name}/draft", {"text": "x", "note": None}),
    ("GET", "/models/{op}", None),
    ("PUT", "/models/{op}/draft", {"deployment": "d", "model": "gpt-4.1", "temperature": 0}),
    ("POST", "/{kind}/{name}/draft/eval", {"include_judge": False}),
    ("GET", "/{kind}/{name}/draft/eval/estimate", None),
    ("GET", "/evals/{eval_id}", None),
    ("POST", "/{kind}/{name}/draft/approve", {"note": None}),
    ("DELETE", "/{kind}/{name}/draft", None),
    ("POST", "/{kind}/{name}/rollback", {"version": 1}),
    ("POST", "/models/{op}/test-call", {"deployment": "d"}),
]


def _concrete(path: str) -> str:
    return (path.replace("{kind}", "prompt").replace("{name}", "synthesize")
            .replace("{op}", "synthesize").replace("{version}", "1")
            .replace("{eval_id}", str(uuid.uuid4())))


def test_every_registry_route_is_in_the_403_matrix() -> None:
    from fdi.modules.evaluation.routers.registry_eval import router as eval_router
    from fdi.modules.llmops.router import gate_router, router

    declared = {(m, r.path.removeprefix(rt.prefix))
                for rt in (router, eval_router, gate_router)
                for r in rt.routes for m in getattr(r, "methods", set())}
    assert declared == {(m, p) for m, p, _ in ROUTES}


@pytest.mark.parametrize(("method", "path", "body"), ROUTES,
                         ids=[f"{m} {p}" for m, p, _ in ROUTES])
async def test_non_admin_gets_403_everywhere(
    make_client, session_factory, invitee, method: str, path: str,
    body: dict[str, object] | None,
) -> None:
    async with make_client(invitee) as client:
        r = await client.request(method, BASE + _concrete(path), json=body)
    assert r.status_code == 403, r.text
    assert await _draft(session_factory, "synthesize") is None


# --------------------------------------------------------------------------
# Draft validation and prices
# --------------------------------------------------------------------------


async def test_draft_text_validation(make_client, session_factory, admin) -> None:
    async with make_client(admin) as client:
        for text in ("", "   \n\t  ", "x" * (MAX_TEXT + 1)):
            r = await client.put(f"{BASE}/prompts/synthesize/draft",
                                 json={"text": text, "note": "bad"})
            assert r.status_code == 422, (len(text), r.text)
        assert await _draft(session_factory, "synthesize") is None

        r = await client.put(f"{BASE}/prompts/synthesize/draft",
                             json={"text": "y" * MAX_TEXT, "note": "at the limit"})
        assert r.status_code == 200, r.text
    stored = await _draft(session_factory, "synthesize")
    assert stored is not None and len(stored.text) == MAX_TEXT


async def test_model_draft_prefills_known_prices(make_client, session_factory, admin) -> None:
    async with make_client(admin) as client:
        r = await client.put(f"{BASE}/models/synthesize/draft", json={
            "deployment": "gpt41mini", "model": "gpt-4.1-mini-2025-04-14",
            "temperature": 0, "note": "cheaper"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["prices_as_of"] == PRICES_AS_OF
        assert (body["draft"]["input_usd_per_mtok"], body["draft"]["output_usd_per_mtok"]) \
            == (0.4, 1.6)
        assert body["draft"]["status"] == "draft"

        # Given prices are kept, and nothing was pre-filled.
        r = await client.put(f"{BASE}/models/synthesize/draft", json={
            "deployment": "gpt41mini", "model": "gpt-4.1-mini", "temperature": 0,
            "input_usd_per_mtok": 0.5, "output_usd_per_mtok": 2.0, "note": None})
        assert r.status_code == 200, r.text
        assert r.json()["prices_as_of"] is None
        assert r.json()["draft"]["input_usd_per_mtok"] == 0.5

        # An unknown model must be priced; a bad config is refused whole.
        r = await client.put(f"{BASE}/models/synthesize/draft", json={
            "deployment": "x", "model": "mystery-model", "temperature": 0})
        assert r.status_code == 422
        assert "prices are required for an unknown model" in r.text
        r = await client.put(f"{BASE}/models/synthesize/draft", json={
            "deployment": "x", "model": "gpt-4.1", "temperature": 3})
        assert r.status_code == 422
        assert "temperature must be between 0 and 2" in r.text

        r = await client.get(f"{BASE}/models/synthesize")
        assert r.status_code == 200
        model = r.json()
        assert model["draft"]["input_usd_per_mtok"] == 0.5  # the refused saves stored nothing
        assert model["live"]["version"] == 1
        assert model["review_only"] is False


# --------------------------------------------------------------------------
# The flow
# --------------------------------------------------------------------------


async def test_full_flow_review_only_operation(make_client, session_factory, admin) -> None:
    name, op = "semantic_classify", "semantic.classify"
    seeded = await _live_prompt(session_factory, name)
    assert seeded.version == 0  # seeded at the code's v0: rollback must reach it
    new_text = seeded.text + "\nBe terse."
    async with make_client(admin) as client:
        r = await client.put(f"{BASE}/prompts/{name}/draft",
                             json={"text": new_text, "note": "terser"})
        assert r.status_code == 200, r.text
        draft = r.json()
        assert draft["status"] == "draft" and draft["origin"] == "screen"

        r = await client.get(f"{BASE}/operations")
        assert r.status_code == 200, r.text
        row = _operation(r.json(), op)
        assert row["review_only"] is True
        assert [p["name"] for p in row["prompts"]] == [name]
        assert row["prompts"][0]["version"] == seeded.version
        assert row["prompts"][0]["hash"] == seeded.hash
        assert row["model"]["version"] == 1
        (summary,) = row["drafts"]
        assert summary["kind"] == "prompt" and summary["version"] == draft["version"]
        assert summary["gate"]["approvable"] is True
        assert summary["gate"]["eval_needed"] is False

        r = await client.get(f"{BASE}/prompts/{name}")
        assert r.status_code == 200, r.text
        detail = r.json()
        assert detail["draft"]["text"] == new_text
        assert "+Be terse." in detail["diff"]
        assert detail["diff"].startswith("--- live v")

        r = await client.post(f"{BASE}/prompt/{name}/draft/approve", json={"note": "ok"})
        assert r.status_code == 200, r.text
        assert r.json() == {"kind": "prompt", "name": name,
                            "version": draft["version"], "status": "live"}

        r = await client.get(f"{BASE}/operations")
        row = _operation(r.json(), op)
        assert row["prompts"][0]["version"] == draft["version"]
        assert row["drafts"] == []

        r = await client.post(f"{BASE}/prompt/{name}/rollback",
                              json={"version": seeded.version})
        assert r.status_code == 200, r.text
        assert r.json()["version"] == seeded.version

        r = await client.get(f"{BASE}/prompts/{name}")
        statuses = {h["version"]: h["status"] for h in r.json()["history"]}
        assert statuses == {draft["version"]: "retired", seeded.version: "live"}
        assert r.json()["draft"] is None and r.json()["diff"] is None

        # A retired version's text stays readable, to draft from (sec 5.5).
        r = await client.get(f"{BASE}/prompts/{name}/versions/{draft['version']}")
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "retired" and r.json()["text"] == new_text
        r = await client.get(f"{BASE}/prompts/{name}/versions/{seeded.version}")
        assert r.json()["status"] == "live" and r.json()["text"] == seeded.text
        assert (await client.get(f"{BASE}/prompts/{name}/versions/99")).status_code == 404

    events = await _registry_events(session_factory, admin)
    assert [e.action for e in events] == [
        "llm_registry.draft_saved", "llm_registry.approved", "llm_registry.rolled_back"]
    assert {e.path for e in events} == {"registry"}


async def test_approval_without_a_passed_eval_is_409_with_the_reason(
    make_client, session_factory, admin
) -> None:
    async with make_client(admin) as client:
        r = await client.put(f"{BASE}/prompts/synthesize/draft",
                             json={"text": "Synthesize, briefly.", "note": None})
        assert r.status_code == 200, r.text
        r = await client.post(f"{BASE}/prompt/synthesize/draft/approve", json={"note": None})
        assert r.status_code == 409
        assert "no eval of this draft" in r.json()["detail"]

        r = await client.get(f"{BASE}/operations")
        (summary,) = _operation(r.json(), "synthesize")["drafts"]
        assert summary["gate"]["approvable"] is False
        assert summary["gate"]["eval_needed"] is True

        r = await client.delete(f"{BASE}/prompt/synthesize/draft")
        assert r.status_code == 204, r.text
        r = await client.delete(f"{BASE}/prompt/synthesize/draft")
        assert r.status_code == 404
    assert await _draft(session_factory, "synthesize") is None


async def test_eval_start_returns_202_and_the_run_reads_back(
    make_client, session_factory, admin
) -> None:
    async with make_client(admin) as client:
        r = await client.post(f"{BASE}/prompt/synthesize/draft/eval",
                              json={"include_judge": False})
        assert r.status_code == 404  # no draft yet

        await client.put(f"{BASE}/prompts/synthesize/draft",
                         json={"text": "Synthesize, briefly.", "note": None})
        r, again = [await client.post(
            f"{BASE}/prompt/synthesize/draft/eval", json={"include_judge": False},
            headers={"Idempotency-Key": "one-eval"}) for _ in range(2)]
        assert r.status_code == 202, r.text
        started = r.json()
        assert (again.status_code, again.json()) == (202, started), "it was sent again"
        assert isinstance(started["estimate_inr"], float)

        r = await client.get(f"{BASE}/evals/{started['eval_id']}")
        assert r.status_code == 200, r.text
        run = r.json()
        assert run["status"] == "queued" and run["operation"] == "synthesize"
        assert run["kind"] == "prompt"

        # One at a time; a review-only operation has no eval.
        r = await client.post(f"{BASE}/prompt/synthesize/draft/eval",
                              json={"include_judge": False})
        assert r.status_code == 409 and "one at a time" in r.json()["detail"]
        await client.put(f"{BASE}/prompts/semantic_classify/draft",
                         json={"text": "Classify.", "note": None})
        r = await client.post(f"{BASE}/prompt/semantic_classify/draft/eval",
                              json={"include_judge": False})
        assert r.status_code == 409 and "review alone" in r.json()["detail"]

        r = await client.get(f"{BASE}/evals/{uuid.uuid4()}")
        assert r.status_code == 404


async def test_unknown_kind_names_and_versions(make_client, session_factory, admin) -> None:
    async with make_client(admin) as client:
        assert (await client.get(f"{BASE}/prompts/no_such_prompt")).status_code == 404
        assert (await client.get(f"{BASE}/models/no.such")).status_code == 404
        r = await client.put(f"{BASE}/prompts/no_such_prompt/draft",
                             json={"text": "x", "note": None})
        assert r.status_code == 404
        r = await client.put(f"{BASE}/models/no.such/draft",
                             json={"deployment": "d", "model": "gpt-4.1", "temperature": 0})
        assert r.status_code == 404
        r = await client.post(f"{BASE}/widget/synthesize/rollback", json={"version": 1})
        assert r.status_code == 422  # `kind` is the literal "prompt" or "model"
        r = await client.post(f"{BASE}/prompt/synthesize/rollback", json={"version": 99})
        assert r.status_code == 404
        r = await client.post(f"{BASE}/model/synthesize/rollback", json={"version": 1})
        assert r.status_code == 409  # v1 is live, not retired


async def test_prod_refuses_drafting_evals_approve_and_discard_but_rolls_back(
    make_client, session_factory, admin, monkeypatch
) -> None:
    name = "semantic_classify"
    seeded = await _live_prompt(session_factory, name)
    async with make_client(admin) as client:
        await client.put(f"{BASE}/prompts/{name}/draft",
                         json={"text": seeded.text + "\nv2", "note": None})
        r = await client.post(f"{BASE}/prompt/{name}/draft/approve", json={"note": None})
        assert r.status_code == 200, r.text
        await client.put(f"{BASE}/prompts/{name}/draft",
                         json={"text": seeded.text + "\nv3", "note": None})

        monkeypatch.setenv("FDI_ENV", "prod")
        get_settings.cache_clear()
        refused = [
            await client.put(f"{BASE}/prompts/{name}/draft",
                             json={"text": "edited in prod", "note": None}),
            await client.put(f"{BASE}/models/synthesize/draft",
                             json={"deployment": "d", "model": "gpt-4.1", "temperature": 0}),
            await client.post(f"{BASE}/prompt/{name}/draft/eval", json={"include_judge": False}),
            await client.post(f"{BASE}/prompt/{name}/draft/approve", json={"note": None}),
            await client.delete(f"{BASE}/prompt/{name}/draft"),
        ]
        assert [r.status_code for r in refused] == [409] * 5, [r.text for r in refused]
        assert all(PROD_REFUSAL in r.json()["detail"] for r in refused)

        r = await client.post(f"{BASE}/prompt/{name}/rollback", json={"version": seeded.version})
        assert r.status_code == 200, r.text
        r = await client.get(f"{BASE}/operations")
        assert r.status_code == 200
    draft = await _draft(session_factory, name)
    assert draft is not None and draft.text.endswith("\nv3")  # untouched by prod
    assert (await _live_prompt(session_factory, name)).version == seeded.version


async def test_eval_start_that_reaps_an_abandoned_eval_writes_both_events(
    make_client, session_factory, admin
) -> None:
    """`start_eval` first fails any eval left queued past the deadline (its
    worker is gone), recording `llm_registry.eval_finished` for it, then
    queues the new one (`llm_registry.eval_started`): two Audit events under
    the one request -- the sentinel's declared exception (conftest
    `_AUDIT_MAY_ALSO_WRITE`)."""
    async with make_client(admin) as client:
        await client.put(f"{BASE}/prompts/synthesize/draft",
                         json={"text": "Synthesize, briefly.", "note": None})
        r = await client.post(f"{BASE}/prompt/synthesize/draft/eval",
                              json={"include_judge": False})
        assert r.status_code == 202, r.text
        stuck = r.json()["eval_id"]
        async with session_factory() as s:
            await s.execute(text("UPDATE llm_eval_run SET created_at = now() - make_interval("
                                 "secs => :secs) WHERE id = :id"),
                            {"id": stuck, "secs": EVAL_DEADLINE_SECONDS + 60})
            await s.commit()

        r = await client.post(f"{BASE}/prompt/synthesize/draft/eval",
                              json={"include_judge": False})
        assert r.status_code == 202, r.text
        request_id = r.headers[HEADER]
        fresh = r.json()["eval_id"]
        r = await client.get(f"{BASE}/evals/{stuck}")
        assert r.json()["status"] == "failed" and r.json()["error"] == ABANDONED

    async with session_factory() as s:
        rows = (await s.execute(
            select(AuditEventRow.action, AuditEventRow.details)
            .where(AuditEventRow.request_id == request_id))).all()
    assert sorted(a for a, _ in rows) == ["llm_registry.eval_finished",
                                          "llm_registry.eval_started"]
    by_action = {row[0]: row[1] for row in rows}
    assert by_action["llm_registry.eval_started"]["eval_run_id"] == fresh


# --------------------------------------------------------------------------
# Test call (R5 Task 5.2)
# --------------------------------------------------------------------------


def _test_call_client(client, monkeypatch, *, fail: Exception | None, usage: bool = True):
    """Route the app's agent client to a real AzureOpenAIAgentClient over a
    fake SDK (no Azure): it raises `fail`, or serves a build."""
    from types import SimpleNamespace

    import fdi.modules.agents.infrastructure.azure_agent as agent_mod
    from fdi.infrastructure.llm.model_policy import ModelCallPolicy
    from fdi.modules.llmops.dependencies import get_model_probe

    seen: list[dict[str, object]] = []

    class FakeSDK:
        def __init__(self, **_: object) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs: object) -> object:
            seen.append(kwargs)
            if fail is not None:
                raise fail
            msg = SimpleNamespace(content="OK", tool_calls=None)
            return SimpleNamespace(
                model="gpt-4.1-2025-04-14", id="r1",
                choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                usage=SimpleNamespace(prompt_tokens=12, completion_tokens=1) if usage else None)

    monkeypatch.setattr(agent_mod, "AzureOpenAI", FakeSDK)
    fake_client = agent_mod.AzureOpenAIAgentClient(
        endpoint="https://x", key="k", deployment="settings-dep", model="gpt-4.1",
        api_version="v", policy=ModelCallPolicy(max_attempts=1, sleep=lambda _: None))
    client._transport.app.dependency_overrides[get_model_probe] = lambda: fake_client
    return seen


async def _test_call_rows(factory: async_sessionmaker[AsyncSession]) -> list[LlmUsageEvent]:
    async with factory() as s:
        return list((await s.scalars(select(LlmUsageEvent).where(
            LlmUsageEvent.source == "registry_test"))).all())


async def test_test_call_reports_unreachable_deployment(
        make_client, session_factory, admin, monkeypatch) -> None:
    """A deleted or renamed deployment: ok=false with the policy's error
    kind, a `failed` ledger row, and an Audit event."""
    import httpx
    import openai

    response = httpx.Response(404, request=httpx.Request("POST", "https://x"))
    missing = openai.NotFoundError("DeploymentNotFound", response=response, body=None)
    async with session_factory() as s:
        await s.execute(delete(LlmUsageEvent).where(LlmUsageEvent.source == "registry_test"))
        await s.commit()
    async with make_client(admin) as client:
        _test_call_client(client, monkeypatch, fail=missing)
        r = await client.post(f"{BASE}/models/synthesize/test-call",
                              json={"deployment": "gone-deployment"})
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": False, "model_build": None, "error_kind": "http_404"}
    rows = await _test_call_rows(session_factory)
    assert len(rows) == 1
    assert (rows[0].status, rows[0].error_kind, rows[0].deployment) == (
        "failed", "http_404", "gone-deployment")
    assert [e.action for e in await _registry_events(session_factory, admin)] == [
        "llm_registry.test_call"]


async def test_test_call_returns_served_build(
        make_client, session_factory, admin, monkeypatch) -> None:
    """The body's deployment overrides the config's; the reply names the
    build Azure served; the ledger row is `ok`, billed to the admin."""
    async with session_factory() as s:
        await s.execute(delete(LlmUsageEvent).where(LlmUsageEvent.source == "registry_test"))
        await s.commit()
    async with make_client(admin) as client:
        seen = _test_call_client(client, monkeypatch, fail=None)
        r = await client.post(f"{BASE}/models/synthesize/test-call",
                              json={"deployment": "candidate"})
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "model_build": "gpt-4.1-2025-04-14",
                            "error_kind": None}
    assert len(seen) == 1 and seen[0]["model"] == "candidate"
    # One trivial tool rides along, so a deployment without tool calls fails here.
    tools = seen[0]["tools"]
    assert isinstance(tools, list) and [t["function"]["name"] for t in tools] == ["noop"]
    rows = await _test_call_rows(session_factory)
    assert len(rows) == 1
    assert (rows[0].status, rows[0].error_kind, rows[0].model_version) == (
        "ok", None, "gpt-4.1-2025-04-14")
    assert rows[0].user_id is not None and rows[0].input_tokens == 12
    # The body's deployment overrode the config's: no config version is stamped.
    assert rows[0].model_config_version is None


async def test_test_call_unknown_operation_is_404(
        make_client, session_factory, admin, monkeypatch) -> None:
    async with make_client(admin) as client:
        _test_call_client(client, monkeypatch, fail=None)
        r = await client.post(f"{BASE}/models/nope/test-call", json={"deployment": "d"})
        assert r.status_code == 404, r.text


async def test_test_call_on_the_stored_config_stamps_its_version_and_bills_no_usage(
        make_client, session_factory, admin, monkeypatch) -> None:
    """The config's own deployment: the ledger row names the config
    version; a reply without usage still writes a (zero-token) row."""
    async with session_factory() as s:
        await s.execute(delete(LlmUsageEvent).where(LlmUsageEvent.source == "registry_test"))
        live = (await LlmRegistryRepository(s).live_models())["synthesize"]
        await s.commit()
    async with make_client(admin) as client:
        _test_call_client(client, monkeypatch, fail=None, usage=False)
        r = await client.post(f"{BASE}/models/synthesize/test-call",
                              json={"deployment": live.deployment})
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True
    [row] = await _test_call_rows(session_factory)
    assert (row.input_tokens, row.output_tokens) == (0, 0)
    assert row.model_config_version == live.version


async def test_test_call_does_not_swallow_a_bug(
        make_client, session_factory, admin, monkeypatch) -> None:
    """Only the model-call policy's and the SDK's errors are an answer; a
    programming error is not reported as a failed deployment."""
    async with make_client(admin) as client:
        _test_call_client(client, monkeypatch, fail=KeyError("bug"))
        with pytest.raises(KeyError):
            await client.post(f"{BASE}/models/synthesize/test-call",
                              json={"deployment": "candidate"})


async def test_deployment_names_and_price_places_are_checked(
        make_client, session_factory, admin) -> None:
    async with make_client(admin) as client:
        for bad in ("", "   ", " lead", "has space", "slash/name", "-dash", "x" * 65):
            r = await client.put(f"{BASE}/models/synthesize/draft", json={
                "deployment": bad, "model": "gpt-4.1", "temperature": 0})
            assert r.status_code == 422, (bad, r.text)
            r = await client.post(f"{BASE}/models/synthesize/test-call",
                                  json={"deployment": bad})
            assert r.status_code == 422, (bad, r.text)
        r = await client.put(f"{BASE}/models/synthesize/draft", json={
            "deployment": "gpt-4.1_mini.v2", "model": "gpt-4.1", "temperature": 0,
            "input_usd_per_mtok": 0.12345, "output_usd_per_mtok": 1})
        assert r.status_code == 422, r.text
        r = await client.put(f"{BASE}/models/synthesize/draft", json={
            "deployment": "gpt-4.1_mini.v2", "model": "gpt-4.1", "temperature": 0,
            "input_usd_per_mtok": 0.1234, "output_usd_per_mtok": 1})
        assert r.status_code == 200, r.text
        assert r.json()["draft"]["input_usd_per_mtok"] == 0.1234
    async with session_factory() as s:
        draft = await LlmRegistryRepository(s).draft_model("synthesize")
    assert draft is not None and str(draft.input_usd_per_mtok) == "0.1234"


async def test_context_names_the_environment_and_known_prices(
        make_client, session_factory, admin, monkeypatch) -> None:
    async with make_client(admin) as client:
        r = await client.get(f"{BASE}/context")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["env"] == "local" and body["is_admin"] is True
        assert body["prices_as_of"] == PRICES_AS_OF
        assert body["known_prices"]["gpt-4.1-mini"] == [0.4, 1.6]
        assert body["langfuse_url"] is None  # no Langfuse host configured
        monkeypatch.setenv("FDI_LANGFUSE_HOST", "http://langfuse-web:3000")
        get_settings.cache_clear()
        r = await client.get(f"{BASE}/context")
        assert r.json()["langfuse_url"] == get_settings().langfuse_ui_url


async def test_eval_estimate_progress_and_version_people(
        make_client, session_factory, admin) -> None:
    """The estimate before an eval; the eval's progress; who created and
    approved each version, by email."""
    async with make_client(admin) as client:
        await client.put(f"{BASE}/prompts/synthesize/draft",
                         json={"text": "Synthesize, briefly.", "note": None})
        r = await client.get(f"{BASE}/prompt/synthesize/draft/eval/estimate")
        assert r.status_code == 200, r.text
        estimate = r.json()
        assert estimate["eval_needed"] is True and estimate["items"] > 0
        assert estimate["estimate_inr"] >= 0
        r = await client.get(f"{BASE}/prompt/synthesize/draft/eval/estimate",
                             params={"include_judge": True})
        assert r.status_code == 200

        await client.put(f"{BASE}/prompts/semantic_classify/draft",
                         json={"text": "Classify.", "note": None})
        r = await client.get(f"{BASE}/prompt/semantic_classify/draft/eval/estimate")
        assert r.json() | {"remaining_cap_inr": None} == {
            "estimate_inr": 0.0, "remaining_cap_inr": None, "eval_needed": False, "items": 0}
        r = await client.get(f"{BASE}/prompt/plan/draft/eval/estimate")
        assert r.status_code == 404  # no draft

        r = await client.post(f"{BASE}/prompt/synthesize/draft/eval",
                              json={"include_judge": False})
        assert r.status_code == 202, r.text
        r = await client.get(f"{BASE}/evals/{r.json()['eval_id']}")
        run = r.json()
        assert run["items_total"] == estimate["items"] and run["items_done"] == 0

        r = await client.post(f"{BASE}/prompt/semantic_classify/draft/approve",
                              json={"note": "ok"})
        assert r.status_code == 200, r.text
        r = await client.get(f"{BASE}/prompts/semantic_classify")
        live = r.json()["live"]
        assert live["created_by_email"] == admin[0]
        assert live["approved_by_email"] == admin[0]
        assert live["promotion_evidence"] is None
        r = await client.get(f"{BASE}/models/synthesize")
        assert r.json()["live"]["created_by_email"] is None  # a seed row
