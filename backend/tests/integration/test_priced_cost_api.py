"""A ledger row priced at its model config (registry R3, #119) is read back
at that price by the costing HTTP endpoint and by `spend_report`
(`fdi-agent costs`): INR = cost_usd x rate, never tokens x settings price."""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient

from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.identity.repository import UserRepository
from fdi.modules.usage.repository import UsageRepository
from fdi.modules.usage.service import SpendCap
from fdi.pipeline.agent_ops import spend_report
from fdi.platform.config import get_settings
from fdi.platform.db.repository import RegistryRepository
from fdi.platform.security import hash_password
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.conftest import authenticate

pytestmark = pytest.mark.integration

RATE = 95.0  # FDI_USD_TO_INR_RATE default
# A non-default config's price: 1M input + 100k output on gpt-4.1-mini (0.4 / 1.6).
PRICED_USD = Decimal("0.56000000")
TOKENS = (1_000_000, 100_000)  # at the settings prices (2.5 / 10) this would be $3.50


@pytest.fixture
def session_factory(migrated_engine):  # type: ignore[no-untyped-def]
    return make_session_factory(migrated_engine)


@pytest.fixture
async def make_client(postgres_url, minio_endpoint, amqp_url, redis_url, monkeypatch, invitee):  # type: ignore[no-untyped-def]
    @asynccontextmanager
    async def _make():  # type: ignore[no-untyped-def]
        for key, value in {
            "FDI_DATABASE_URL": postgres_url, "FDI_BROKER_URL": amqp_url,
            "FDI_RESULT_BACKEND": redis_url, "FDI_S3_ENDPOINT": minio_endpoint,
            "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
            "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
        }.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        from fdi.api.app import create_app

        app = create_app()
        async with (app.router.lifespan_context(app),
                    AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c):
            await authenticate(c, invitee)
            yield c

    return _make


async def _priced_row(session_factory) -> tuple[str, str]:  # type: ignore[no-untyped-def]
    """One document with one priced LLM row, spent by a fresh user."""
    doc_id, run_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with session_factory() as s:
        user = await UserRepository(s).create(
            email=f"priced-{uuid.uuid4().hex}@example.test",
            password_hash=hash_password("correct-horse-battery-staple"))
        repo = RegistryRepository(s)
        await repo.create_document(doc_id)
        await repo.start_run(run_id, doc_id, "semantic", 5, "hash1", "corr-priced")
        await UsageRepository(s).record_llm_usage(
            str(uuid.uuid4()), doc_id=doc_id, stage_run_id=run_id, source="semantic_classify",
            correlation_id="corr-priced", model="gpt-4.1-mini", input_tokens=TOKENS[0],
            output_tokens=TOKENS[1], duration_ms=1, user_id=str(user.id),
            model_config_version=3, cost_usd=PRICED_USD)
        await s.commit()
        return doc_id, str(user.id)


async def test_a_priced_row_is_costed_at_its_config_over_http(session_factory, make_client
                                                              ) -> None:
    doc_id, _ = await _priced_row(session_factory)
    async with make_client() as client:
        cost = (await client.get(f"/documents/{doc_id}/cost")).json()
        events = (await client.get(f"/documents/{doc_id}/cost/events")).json()
    assert cost["total_cost_inr"] == pytest.approx(float(PRICED_USD) * RATE)
    (llm,) = [r for r in cost["by_source"] if r["source"] == "semantic_classify"]
    assert llm["cost_inr"] == pytest.approx(float(PRICED_USD) * RATE)
    assert [e["cost_inr"] for e in events["events"]] == pytest.approx([float(PRICED_USD) * RATE])


async def test_spend_report_costs_a_priced_row_at_its_config(session_factory) -> None:
    _, user_id = await _priced_row(session_factory)
    prices = SpendCap(cap_inr=0, input_usd_per_mtok=2.5, output_usd_per_mtok=10.0,
                      usd_to_inr=RATE)
    async with session_factory() as s:
        report = await spend_report(s, prices, days=1, now=datetime.now(UTC))
    (mine,) = [r for r in report.by_invitee if r.user_id == user_id]
    assert mine.inr == pytest.approx(float(PRICED_USD) * RATE)
    assert mine.inr != pytest.approx(prices.inr(*TOKENS))
