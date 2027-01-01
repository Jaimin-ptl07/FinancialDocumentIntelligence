"""The alerts on report processing over a real Postgres: each fires, and clears (#226). The
database is shared with every other test, so each looks for what it put there itself."""

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from sqlalchemy import DateTime, delete, func, select, update

import fdi.workers.composition  # noqa: F401 -- registers every stage
from fdi.modules.agents.runtime.ops import (
    PROCESSING_BACKLOG,
    SERVICE_UNAVAILABLE,
    STOPPED_STEPS,
    Alert,
    AlertThresholds,
    check_alerts,
)
from fdi.modules.documents import close_open_steps
from fdi.modules.documents.models import (
    Document,
    ProcessingBatch,
    ProcessingRun,
    ServiceHealth,
    StageRun,
)
from fdi.modules.identity.models import AppUser
from fdi.modules.usage import SpendCap

pytestmark = pytest.mark.integration

PRICES = SpendCap(cap_inr=0, input_usd_per_mtok=2.5, output_usd_per_mtok=10.0, usd_to_inr=95.0)
NOW = func.clock_timestamp(type_=DateTime(timezone=True))


@pytest.fixture(autouse=True)
async def _an_empty_queue(session_factory) -> AsyncIterator[None]:
    """Other tests leave open and stopped steps, and breakers that are open."""
    async def clean() -> None:
        async with session_factory() as s:
            await close_open_steps(s)
            await s.execute(delete(ServiceHealth))
            # No step has started lately.
            await s.execute(update(StageRun).where(StageRun.started_at.is_not(None)).values(
                started_at=NOW - timedelta(days=30)))
            # What has stopped until now is no news: it stopped long ago. Last, as every
            # other change of a row sets `updated_at`.
            await s.execute(update(StageRun).where(StageRun.status == "failed").values(
                updated_at=NOW - timedelta(days=30)))
            await s.commit()
    await clean()
    yield
    await clean()


async def alerts(session_factory) -> dict[str, Alert]:
    async with session_factory() as s:
        return {a.kind: a for a in await check_alerts(s, AlertThresholds(), PRICES)}


async def a_step(session_factory, **columns: object) -> str:
    """An open Processing run with one step."""
    doc_id, run_id, step_id = (str(uuid.uuid4()) for _ in range(3))
    async with session_factory() as s:
        s.add(Document(id=doc_id, checksum=uuid.uuid4().hex, filename="secret name.pdf",
                       doc_key=doc_id, version=1))
        await s.flush()
        s.add(ProcessingRun(id=run_id, doc_id=doc_id, from_stage="index", plan=["index"]))
        await s.flush()
        s.add(StageRun(**{
            "id": step_id, "doc_id": doc_id, "stage_name": "index", "processing_run_id": run_id,
            "status": "queued", "created_at": NOW - timedelta(hours=3)} | columns))
        await s.commit()
    return step_id


async def change(session_factory, step_id: str, **values: object) -> None:
    async with session_factory() as s:
        await s.execute(update(StageRun).where(StageRun.id == step_id).values(**values))
        await s.commit()


async def test_a_stopped_step_alerts_until_it_is_made_again(session_factory) -> None:
    assert STOPPED_STEPS not in await alerts(session_factory)
    step_id = await a_step(session_factory, status="failed", error_kind="refused",
                           error="secret text", updated_at=NOW)
    alert = (await alerts(session_factory))[STOPPED_STEPS]
    assert (alert.value, alert.details) == (1, {"refused": 1})
    assert "secret" not in repr(alert)
    await change(session_factory, step_id, status="done", artifact_key="k", output_hash="h",
                 updated_at=NOW)
    assert STOPPED_STEPS not in await alerts(session_factory)


async def test_an_old_failure_is_no_news(session_factory) -> None:
    await a_step(session_factory, status="failed", error="KeyError",
                 updated_at=NOW - timedelta(days=90))
    assert STOPPED_STEPS not in await alerts(session_factory)


async def test_a_service_that_stays_away_alerts_until_it_is_back(session_factory) -> None:
    async with session_factory() as s:
        s.add(ServiceHealth(
            service="vector_store", state="open", unavailable_since=NOW - timedelta(seconds=30),
            retry_at=NOW + timedelta(minutes=5), cooldown_seconds=30, last_error="secret"))
        await s.commit()
    assert SERVICE_UNAVAILABLE not in await alerts(session_factory), "a blip"

    async def health(**values: object) -> None:
        async with session_factory() as s:
            await s.execute(update(ServiceHealth).values(**values))
            await s.commit()

    await health(unavailable_since=NOW - timedelta(hours=2))
    await a_step(session_factory, available_at=NOW - timedelta(hours=2))
    found = await alerts(session_factory)
    assert "The search service unavailable since" in found[SERVICE_UNAVAILABLE].message
    assert "1 step(s) wait" in found[SERVICE_UNAVAILABLE].message
    assert "secret" not in repr(found[SERVICE_UNAVAILABLE])
    assert PROCESSING_BACKLOG not in found, "it waits for the service, on purpose"
    await health(state="closed", unavailable_since=None, retry_at=None)
    found = await alerts(session_factory)
    assert SERVICE_UNAVAILABLE not in found and PROCESSING_BACKLOG in found


async def test_work_that_waits_too_long_alerts_until_it_is_done(session_factory) -> None:
    step_id = await a_step(session_factory, available_at=NOW - timedelta(minutes=10))
    assert PROCESSING_BACKLOG not in await alerts(session_factory)

    async def details(**values: object) -> dict[str, object] | None:
        await change(session_factory, step_id, **values)
        alert = (await alerts(session_factory)).get(PROCESSING_BACKLOG)
        return None if alert is None else {
            k: v for k, v in alert.details.items() if k != "oldest_seconds"}

    assert await details(available_at=NOW - timedelta(hours=2)) == {"standing_still": 1}
    assert await details(available_at=NOW + timedelta(minutes=10)) is None, "its next attempt"
    assert await details(owed_since=NOW - timedelta(hours=2), error="AccessDenied") == {
        "cannot_start": 1}
    assert await details(status="running", error=None, started_at=NOW - timedelta(hours=2),
                         heartbeat_at=NOW) is None, "it is at work"
    assert await details(heartbeat_at=NOW - timedelta(hours=2)) == {"worker_gone": 1}
    assert await details(status="done", artifact_key="k", output_hash="h") is None


async def test_work_that_waits_for_its_turn_is_no_backlog(session_factory) -> None:
    """Two long steps are at work, and an upload has waited for 70 minutes."""
    long_ago = NOW - timedelta(minutes=70)
    busy = [await a_step(session_factory, status="running", started_at=long_ago,
                         heartbeat_at=NOW) for _ in range(2)]
    await a_step(session_factory, available_at=long_ago)
    assert PROCESSING_BACKLOG not in await alerts(session_factory)
    for step_id in busy:
        await change(session_factory, step_id, status="done", artifact_key="k", output_hash="h")
    assert PROCESSING_BACKLOG in await alerts(session_factory), "both places are free"
    await change(session_factory, busy[0], started_at=NOW - timedelta(minutes=5))
    assert PROCESSING_BACKLOG not in await alerts(session_factory), "steps start again"


async def test_what_a_paused_batch_holds_back_is_no_backlog(session_factory) -> None:
    step_id, batch_id = await a_step(
        session_factory, available_at=NOW - timedelta(hours=2)), str(uuid.uuid4())
    async with session_factory() as s:
        owner = str(uuid.uuid4())
        s.add(AppUser(id=owner, email=f"{owner}@example.com", password_hash="x"))
        await s.flush()
        s.add(ProcessingBatch(id=batch_id, name="b", owner_id=owner, status="paused",
                              pause_reason="person", spending_limit_inr=1))
        await s.flush()
        run_id = select(StageRun.processing_run_id).where(StageRun.id == step_id)
        await s.execute(update(ProcessingRun).where(ProcessingRun.id.in_(run_id))
                        .values(batch_id=batch_id))
        await s.commit()
    assert PROCESSING_BACKLOG not in await alerts(session_factory)

    async def resumed(hours: float) -> bool:
        async with session_factory() as s:
            await s.execute(update(ProcessingBatch).where(ProcessingBatch.id == batch_id).values(
                status="running", pause_reason=None, resumed_at=NOW - timedelta(hours=hours)))
            await s.commit()
        return PROCESSING_BACKLOG in await alerts(session_factory)

    assert not await resumed(0.1), "it could not have run before"
    assert await resumed(1.5)
