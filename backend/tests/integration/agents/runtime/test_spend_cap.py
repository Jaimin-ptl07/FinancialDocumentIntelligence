"""The per-Invitee daily spend cap against Postgres (S10, story 4): what an
Invitee has spent is read from the usage ledger; at the cap, nothing more is
queued; under it, what is left becomes the run's allowance, and a run that
spends it stops with a partial answer, never a guess."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from fdi.modules.agents.domain.runtime import Budget
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.modules.usage import DailySpendExceeded, SpendCap, spend_today
from tests.integration.agents.runtime.conftest import BIG_BUDGET, new_user, run_row
from tests.integration.agents.runtime.hardening_support import seed_spend
from tests.integration.agents.runtime.supervisor_support import (
    Acme,
    RoleAgent,
    call,
    reply,
    seed_acme,
)

pytestmark = pytest.mark.integration

# 100 INR a day; 1 Mtok output = 950 INR, so the allowance is tokens_for(...).
CAP = SpendCap(cap_inr=100.0, input_usd_per_mtok=2.5, output_usd_per_mtok=10.0,
               usd_to_inr=95.0)


async def _submit(session_factory, user_id, *, budget: Budget = BIG_BUDGET,  # type: ignore[no-untyped-def]
                  cap: SpendCap | None = CAP) -> str:
    async with session_factory() as s:
        submitted = await AgentRunService.submit(
            s, SupervisorGraph(), user_id=user_id, request="ACME revenue FY2025-26?",
            params={}, base_budget=budget, correlation_id=str(uuid.uuid4()), spend_cap=cap)
        await s.commit()
    return submitted.run_id


async def test_spend_is_read_from_the_ledger_per_invitee_and_per_day(session_factory) -> None:
    me, other = await new_user(session_factory), await new_user(session_factory)
    await seed_spend(session_factory, me, input_tokens=100_000, output_tokens=10_000)
    await seed_spend(session_factory, me, input_tokens=999_999, output_tokens=0,
                     at=datetime.now(UTC) - timedelta(days=2))  # an earlier day
    await seed_spend(session_factory, other, input_tokens=5_000_000, output_tokens=0)
    async with session_factory() as s:
        today = await spend_today(s, me, CAP)
    assert (today.input_tokens, today.output_tokens, today.calls) == (100_000, 10_000, 1)
    assert today.spent_inr == pytest.approx(23.75 + 9.5)
    assert today.remaining_inr == pytest.approx(100 - 33.25)


async def test_at_the_cap_nothing_is_queued(session_factory) -> None:
    me = await new_user(session_factory)
    await seed_spend(session_factory, me, input_tokens=0, output_tokens=120_000)  # 114 INR
    with pytest.raises(DailySpendExceeded) as err:
        await _submit(session_factory, me)
    assert err.value.today.exhausted
    async with session_factory() as s:
        from sqlalchemy import text

        runs = (await s.execute(text("SELECT count(*) FROM agent_run WHERE user_id = :u"),
                                {"u": me})).scalar_one()
    assert runs == 0
    # No cap configured: admitted.
    assert await _submit(session_factory, me, cap=None)


async def test_what_is_left_becomes_the_runs_allowance(session_factory, no_live_models) -> None:
    me = await new_user(session_factory)
    await seed_spend(session_factory, me, input_tokens=0, output_tokens=50_000)  # 47.5 INR
    run = await run_row(session_factory, await _submit(session_factory, me))
    allowance = Budget.from_dict(run.budget).daily_allowance_tokens
    assert allowance == CAP.tokens_for(100.0 - 47.5)


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


async def test_a_run_that_spends_its_allowance_stops_partial_not_with_a_guess(
    session_factory, make_runtime, acme
) -> None:
    me = await new_user(session_factory)
    # Leave ~1,500 tokens of allowance: the understand step (900) and one
    # research turn (900) spend it.
    remaining_inr = CAP.inr(0, 1_500)
    await seed_spend(session_factory, me, input_tokens=0,
                     output_tokens=CAP.tokens_for(100.0 - remaining_inr))
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name]}, tokens=900)],
        "research": [call("search_company_documents", query="revenue", tokens=900)],
    })
    run_id = await _submit(session_factory, me)
    runtime = make_runtime(agent, graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    assert await runtime.execute(run_id, 1) == "completed_partial"
    run = await run_row(session_factory, run_id)
    assert run.stop_reason == "daily_spend_cap"
    assert "could not verify" in run.result["answer"]
    assert "synthesize" not in agent.roles()  # no model call after the cap
    # Its spend was recorded against the Invitee, with attempts.
    async with session_factory() as s:
        from sqlalchemy import text

        rows = (await s.execute(text(
            "SELECT user_id, attempts FROM llm_usage_event WHERE agent_run_id = :r"),
            {"r": run_id})).all()
    assert rows and all(u == me and a == 1 for u, a in rows)


@pytest.fixture
async def client_for(postgres_url, minio_endpoint, amqp_url, redis_url, monkeypatch,
                     session_factory, _checkpoints):
    from contextlib import asynccontextmanager

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import text

    from fdi.platform.config import get_settings
    from tests.conftest import TEST_SIGNING_SECRET
    from tests.integration.agents.runtime.conftest import RecordingAgent
    from tests.integration.conftest import INVITEE_PASSWORD, authenticate

    @asynccontextmanager
    async def _make(user_id: str, cap_inr: str):
        for key, value in {
            "FDI_DATABASE_URL": postgres_url, "FDI_BROKER_URL": amqp_url,
            "FDI_RESULT_BACKEND": redis_url, "FDI_S3_ENDPOINT": minio_endpoint,
            "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
            "FDI_AUTH_SECRET": TEST_SIGNING_SECRET, "FDI_RATE_LIMIT_MAX_CONCURRENT_JOBS": "50",
            "FDI_DAILY_COST_CAP_INR": cap_inr,
        }.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        from fdi.api.app import create_app
        from fdi.modules.agents.dependencies import get_agent_client

        async with session_factory() as s:
            email = (await s.execute(text("SELECT email FROM app_user WHERE id = :id"),
                                     {"id": user_id})).scalar_one()
        app = create_app()
        app.dependency_overrides[get_agent_client] = lambda: RecordingAgent([])
        async with (app.router.lifespan_context(app),
                    AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c):
            await authenticate(c, (email, INVITEE_PASSWORD))
            yield c

    return _make


async def test_an_invitee_sees_their_spend_and_is_refused_at_the_cap_over_http(
    client_for, session_factory
) -> None:
    me = await new_user(session_factory)
    # Default prices (2.5 / 10 USD per Mtok, 95 INR/USD): 100k output = 95 INR.
    await seed_spend(session_factory, me, input_tokens=0, output_tokens=100_000)
    async with client_for(me, "100") as client:
        today = (await client.get("/api/v1/usage/today")).json()
        assert today["capped"] and today["cap_inr"] == 100.0
        assert today["spent_inr"] == 95.0 and today["remaining_inr"] == 5.0
        assert (await client.post("/ask", json={"question": "Revenue?"})).status_code == 202

    await seed_spend(session_factory, me, input_tokens=0, output_tokens=10_000)  # 104.5 INR
    async with client_for(me, "100") as client:
        refused = await client.post("/ask", json={"question": "Revenue?"})
        assert refused.status_code == 429
        body = refused.json()
        assert body["reason"] == "daily_cost_cap" and body["limit_inr"] == 100.0
        assert int(refused.headers["Retry-After"]) == body["reset_seconds"] > 0
        created = await client.post("/api/v1/conversations", json={})
        conversation_id = created.json()["conversation_id"]
        posted = await client.post(f"/api/v1/conversations/{conversation_id}/messages",
                                   json={"message": "Revenue?"})
        assert posted.status_code == 429  # every Agent-run surface is capped

    async with client_for(me, "0") as client:  # no cap configured
        assert (await client.get("/api/v1/usage/today")).json()["capped"] is False


@pytest.fixture
async def no_live_models(session_factory):  # type: ignore[no-untyped-def]
    """The registry tables are shared (other modules wipe and seed them), so
    a test that prices by the live model configs starts and ends with none."""
    from sqlalchemy import delete

    from fdi.modules.llmops.models import ModelConfigRow

    async def wipe() -> None:
        async with session_factory() as s:
            await s.execute(delete(ModelConfigRow))
            await s.commit()

    await wipe()
    yield
    await wipe()


async def _live_models(session_factory, prices, *, skip: frozenset[str] = frozenset()  # type: ignore[no-untyped-def]
                       ) -> None:
    from decimal import Decimal

    from fdi.modules.llmops.repository import LlmRegistryRepository
    from fdi.shared.llm.call import Operation

    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        for op in Operation:
            if op.value not in skip:
                await repo.seed_live_model(
                    op.value, 1, deployment="cheap", model="gpt-4.1-nano", temperature=0.0,
                    prices=(Decimal(str(prices[0])), Decimal(str(prices[1]))))
        await s.commit()


async def test_spend_cap_counts_a_cheap_model_cheaply(session_factory, no_live_models) -> None:
    """Registry R3 (G6): a run on a model config priced at 1/10 of the
    settings prices spends 1/10 of what the same tokens cost at settings
    prices, so the Invitee is not refused for spend they did not make. What
    is left is still turned into tokens at the settings prices: an outage
    would bill at them however cheap the live configs are."""
    from fdi.shared.llm.pricing import llm_cost_usd

    cheap = (0.25, 1.0)  # 1/10 of CAP's 2.5 / 10
    await _live_models(session_factory, cheap)
    me = await new_user(session_factory)
    # 120k output tokens: 114 INR at settings prices (over the cap), 11.4 at the config's.
    await seed_spend(session_factory, me, input_tokens=0, output_tokens=120_000,
                     cost_usd=llm_cost_usd(0, 120_000, *cheap))
    async with session_factory() as s:
        today = await spend_today(s, me, CAP)
    assert today.spent_inr == pytest.approx(CAP.inr(0, 120_000) / 10)
    assert not today.exhausted

    run = await run_row(session_factory, await _submit(session_factory, me))
    allowance = Budget.from_dict(run.budget).daily_allowance_tokens
    assert allowance == CAP.tokens_for(100.0 - 11.4)


async def test_the_allowance_is_bought_at_the_dearest_rate_a_call_may_cost(
    session_factory, no_live_models
) -> None:
    """The settings prices always count (an outage serves the settings
    model); a live config dearer than them sets the rate."""
    from dataclasses import replace

    me = await new_user(session_factory)
    await seed_spend(session_factory, me, input_tokens=0, output_tokens=50_000)  # 47.5 INR
    run = await run_row(session_factory, await _submit(session_factory, me))
    assert Budget.from_dict(run.budget).daily_allowance_tokens == CAP.tokens_for(100.0 - 47.5)

    others = frozenset(op.value for op in _operations() if op.value != "ask.turn")
    await _live_models(session_factory, (0.25, 1.0), skip=frozenset({"ask.turn"}))
    await _live_models(session_factory, (30.0, 60.0), skip=others)  # dearer than settings
    run = await run_row(session_factory, await _submit(session_factory, me))
    assert Budget.from_dict(run.budget).daily_allowance_tokens == replace(
        CAP, dearest_usd_per_mtok=60.0).tokens_for(100.0 - 47.5)


async def test_an_unreadable_registry_prices_the_allowance_at_settings(
    session_factory, no_live_models, monkeypatch
) -> None:
    """M1: `admit_spend` reads the live configs on every submit; when that
    read fails, the submit still goes through, at the settings prices."""
    from sqlalchemy.exc import OperationalError

    from fdi.modules.llmops.repository import LlmRegistryRepository

    async def broken(self):  # type: ignore[no-untyped-def]
        raise OperationalError("SELECT llm_model_config", {}, Exception("registry down"))

    await _live_models(session_factory, (30.0, 60.0))
    monkeypatch.setattr(LlmRegistryRepository, "live_models", broken)
    me = await new_user(session_factory)
    await seed_spend(session_factory, me, input_tokens=0, output_tokens=50_000)  # 47.5 INR
    run = await run_row(session_factory, await _submit(session_factory, me))
    assert Budget.from_dict(run.budget).daily_allowance_tokens == CAP.tokens_for(100.0 - 47.5)


def _operations():  # type: ignore[no-untyped-def]
    from fdi.shared.llm.call import Operation

    return list(Operation)
