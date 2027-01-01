"""A Batch stops at its spending limit, on Postgres and MinIO (E2 spec §7).

What counts against the limit is also covered without a database, in
tests/unit/documents/test_spending.py, and the whole of it with real workers in F19
(test_processing_failures.py)."""

import asyncio
import copy
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
import sqlalchemy
from sqlalchemy import select

from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.documents import DocumentRepository, stop_waiting_steps
from fdi.modules.documents.models import ServiceHealth
from fdi.modules.documents.pipeline.failures import BreakerRules, Service
from fdi.modules.documents.repositories.batches import BatchRepository
from fdi.modules.documents.repositories.health import HealthRepository
from fdi.modules.documents.services import batches as service
from fdi.modules.documents.services import ocr_operations
from fdi.modules.documents.services.batches import LimitReached
from tests.integration.companies.test_company_filings_api import (  # noqa: F401
    create_company,
    started,
    upload,
)
from tests.integration.documents.test_batches import (  # noqa: F401
    BATCHES,
    DAY,
    Batch,
    admin,
    create_batch,
    labelled,
    new_batch,
    scanned,
)
from tests.integration.documents.test_dispatching import (  # noqa: F401
    Broker,
    _nothing_left_open,
    ago,
    broker,
    send,
    sweep,
)
from tests.integration.documents.test_leased_steps import Report
from tests.integration.documents.test_ocr_operations import ESTIMATE, Scanned
from tests.integration.documents.test_paid_answers import (  # noqa: F401
    COST,
    Labelled,
    _every_service_is_there,
    at,
)
from tests.unit.documents.test_ocr_operations import Killed, nothing, raising

# ruff: noqa: F811 -- pytest's fixtures are imported, and named as parameters

pytestmark = pytest.mark.integration


async def limit(batch: Batch, inr: Decimal | int) -> None:
    async with batch.sf() as s:
        await service.change_batch(s, batch.id, name=None, spending_limit_inr=Decimal(inr))
        await s.commit()


async def room(batch: Batch) -> Decimal:
    async with batch.sf() as s:
        return await BatchRepository(s).room(batch.id)


async def is_at_its_limit(batch: Batch) -> bool:
    row = await batch.row()
    return (row.status, row.pause_reason) == ("paused", "spending_limit")


async def pauses_on_record(batch: Batch) -> list[tuple[str, str | None]]:
    """(who, user) of each."""
    async with batch.sf() as s:
        events = await s.scalars(select(AuditEventRow).where(
            AuditEventRow.subject_id == batch.id, AuditEventRow.action == "batch.paused"))
        return [(event.actor_kind, event.user_id) for event in events]


async def each_in_a_worker_of_its_own[R: Report](
    deliver: Callable[[R], Awaitable[object]], *reports: R
) -> None:
    """All at the same time: each with its own thread, event loop and connections."""
    def work(report: R) -> None:
        async def run() -> None:
            engine = make_engine(report.database_url)
            try:
                own = copy.copy(report)
                own.sf = make_session_factory(engine)
                await deliver(own)
            finally:
                await engine.dispose()

        asyncio.run(run())

    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(len(reports)) as threads:
        await asyncio.gather(*(loop.run_in_executor(threads, work, r) for r in reports))


async def more[R: Report](like: R) -> R:
    """Another Report of the same kind."""
    return await type(like)(like.sf, like.store, like.database_url).create()  # type: ignore


# --- questions to a model ---------------------------------------------------------------------


async def test_no_question_is_asked_at_the_limit(
    labelled: Labelled, new_batch, broker: Broker
) -> None:
    batch = await new_batch(labelled, running=True)
    await limit(batch, 2 * COST)
    await labelled.deliver("ast")
    step = await labelled.label()
    assert labelled.client.asked == ["S0", "S1"], "the second used up what was left"
    assert (step.status, step.attempt, step.error_kind) == ("queued", 1, "spending_limit")
    assert (step.lease_token, step.started_at, step.dispatched_at) == (None, None, None)
    assert await is_at_its_limit(batch) and await room(batch) == 0
    assert await pauses_on_record(batch) == [("system", None)]
    assert await send(labelled, broker) == 0 and await sweep(labelled) == 0

    assert await labelled.deliver("semantic") == (), "nor by a message that was under way"
    assert len(labelled.client.asked) == 2
    assert await pauses_on_record(batch) == [("system", None)]


async def test_raising_the_limit_and_resuming_goes_on_without_paying_twice(
    labelled: Labelled, new_batch, broker: Broker
) -> None:
    batch = await new_batch(labelled, running=True)
    await limit(batch, 2 * COST)
    await labelled.deliver("ast")
    await labelled.label()
    with pytest.raises(LimitReached, match=r"INR 0\.67 of its limit"):
        await batch.resume()
    await limit(batch, 100)
    assert await is_at_its_limit(batch), "a person decides when it goes on"
    assert await send(labelled, broker) == 0
    await batch.resume()
    assert await send(labelled, broker) == 1
    done = await labelled.label()
    assert (done.status, done.attempt, done.error_kind) == ("done", 1, None)
    assert labelled.client.asked == ["S0", "S1", "S2", "S3", "S4"]
    assert (await batch.totals())[1] == 5 * COST
    await labelled.deliver("chunks")
    assert await batch.status() == "finished"


async def test_two_workers_overspend_by_at_most_one_call_each(
    labelled: Labelled, new_batch
) -> None:
    """Both ask while there is a little room left, and are at the model together."""
    other = await more(labelled)
    batch = await new_batch(labelled, other, running=True)
    little = Decimal("0.1")
    await limit(batch, little)
    together = threading.Barrier(2)
    for report in (labelled, other):
        await report.deliver("ast")
        report.client.before = at("S0", lambda: together.wait(60))
    await each_in_a_worker_of_its_own(lambda r: r.label(), labelled, other)
    assert labelled.client.asked == other.client.asked == ["S0"]
    assert (await batch.totals())[1] == 2 * COST
    assert await room(batch) == little - 2 * COST
    assert await is_at_its_limit(batch)
    assert await pauses_on_record(batch) == [("system", None)], "once"


async def test_asking_waits_for_nobody_while_there_is_room(
    labelled: Labelled, new_batch, session_factory
) -> None:
    """Somebody holds the Batch's row. Only who would stop it, or sends a PDF, needs that."""
    batch = await new_batch(labelled, running=True)
    await labelled.deliver("ast")
    async with session_factory() as s:
        await BatchRepository(s).lock(batch.id)
        assert (await asyncio.wait_for(labelled.label(), 60)).status == "done"


async def test_lowering_the_limit_stops_the_next_call(labelled: Labelled, new_batch) -> None:
    batch = await new_batch(labelled, running=True)
    await labelled.deliver("ast")
    labelled.client.before = at("S2", lambda: labelled.from_another_process(
        f"UPDATE processing_batch SET spending_limit_inr = 0.5 WHERE id = '{batch.id}'"))
    await labelled.label()
    assert labelled.client.asked == ["S0", "S1", "S2"]
    assert await is_at_its_limit(batch)


# --- OCR --------------------------------------------------------------------------------------


async def test_a_pdf_whose_estimate_passes_the_limit_is_not_sent(
    scanned: Scanned, new_batch
) -> None:
    batch = await new_batch(scanned, running=True)
    await limit(batch, ESTIMATE - 1)
    assert await scanned.read() == "spending_limit"
    assert scanned.azure.submits == 0 and await scanned.operations() == []
    [step] = await scanned.steps("ocr")
    assert (step.status, step.attempt) == ("queued", 1)
    assert await is_at_its_limit(batch)
    assert await pauses_on_record(batch) == [("system", None)]

    await limit(batch, ESTIMATE)
    await batch.resume()
    assert await scanned.read() == "done", "it may use up the limit"
    assert await room(batch) == ESTIMATE - 3, "Azure read fewer pages than the file has"


@pytest.mark.parametrize(("most", "submits"), [(499, 0), (500, 1)])
async def test_a_pdf_whose_pages_cannot_be_counted_is_taken_to_have_500(
    scanned: Scanned, new_batch, monkeypatch: pytest.MonkeyPatch, most: int, submits: int
) -> None:
    monkeypatch.setattr(ocr_operations, "count_pages", lambda pdf: None)
    batch = await new_batch(scanned, running=True)
    await limit(batch, most)
    await scanned.read()
    assert scanned.azure.submits == submits


async def test_two_workers_cannot_both_take_the_last_of_the_room(
    scanned: Scanned, new_batch
) -> None:
    """Each PDF would fit alone. Whoever is second sees what the first has set aside, or what
    it cost."""
    other = await more(scanned)
    batch = await new_batch(scanned, other, running=True)
    await limit(batch, ESTIMATE + 2)
    await each_in_a_worker_of_its_own(lambda r: r.read(), scanned, other)
    assert scanned.azure.submits + other.azure.submits == 1
    assert (await batch.totals())[1] == 3 and await is_at_its_limit(batch)


async def test_an_uncertain_charge_counts_and_the_second_sending_is_asked_about_too(
    scanned: Scanned, new_batch
) -> None:
    batch = await new_batch(scanned, running=True)
    await limit(batch, 2 * ESTIMATE - 1)
    scanned.azure.on_submit = raising(Killed())
    await scanned.killed()
    assert await room(batch) == ESTIMATE - 1, "Azure may have it"
    scanned.azure.on_submit = nothing
    assert await scanned.read() == "spending_limit"
    assert scanned.azure.submits == 1 and await scanned.states() == ["uncertain"]
    assert (await batch.totals())[1] == ESTIMATE and await room(batch) == ESTIMATE - 1


async def test_what_an_everyday_run_sent_is_not_the_batch_s_to_pay(
    scanned: Scanned, new_batch
) -> None:
    """That run stopped while Azure was reading. The Batch only collects the result."""
    await scanned.request("ocr")
    scanned.azure.on_collect = raising(Killed())
    for _ in range(3):
        await scanned.killed()
    everyday = await scanned.run()
    assert (everyday.outcome, everyday.cost_inr) == ("stopped", ESTIMATE)

    batch = await new_batch(scanned, running=True)
    await limit(batch, 1)
    assert await room(batch) == 1
    scanned.azure.on_collect = nothing
    assert await scanned.read() == "done" and scanned.azure.submits == 1
    assert await room(batch) == 1 and await batch.status() == "running"
    assert await scanned.charged() == ([(3, False)], 3)


async def test_deleting_a_report_gives_no_money_back(scanned: Scanned, new_batch) -> None:
    other = await more(scanned)
    batch = await new_batch(scanned, other, running=True)
    scanned.azure.on_collect = raising(Killed())
    await scanned.killed()
    before = await room(batch)
    assert before == 100 - ESTIMATE
    async with batch.sf() as s:
        await DocumentRepository(s).delete(scanned.id)
        await s.commit()
    assert await room(batch) == before and (await batch.totals())[1] == ESTIMATE


# --- while it is paused by the limit ------------------------------------------------------------


async def test_what_costs_nothing_goes_on_at_the_limit(
    scanned: Scanned, new_batch, broker: Broker
) -> None:
    """What Azure has read is collected, and what follows is made. A person's pause stops
    that too."""
    other = await more(scanned)
    batch = await new_batch(scanned, other, running=True)
    await limit(batch, ESTIMATE + 1)
    scanned.azure.on_collect = raising(Killed())
    await scanned.killed()
    assert await other.read() == "spending_limit" and await is_at_its_limit(batch)

    scanned.azure.on_collect = nothing
    assert await scanned.read() == "done" and scanned.azure.submits == 1
    [after] = await scanned.steps("after")
    async with batch.sf() as s:
        await s.execute(sqlalchemy.text(
            "UPDATE processing_batch SET pause_reason = 'person' WHERE id = :id"),
            {"id": batch.id})
        await s.commit()
    assert await send(scanned, broker) == 0
    async with batch.sf() as s:
        await s.execute(sqlalchemy.text(
            "UPDATE processing_batch SET pause_reason = 'spending_limit' WHERE id = :id"),
            {"id": batch.id})
        await s.commit()
    assert await send(scanned, broker) == 1 and broker.messages == [after.id]
    await scanned.deliver("after")
    assert await scanned.outcome() == "complete"
    assert other.azure.submits == 0 and await other.outcome() is None


async def test_a_paid_step_is_tried_once_at_the_limit(
    labelled: Labelled, new_batch, broker: Broker
) -> None:
    """All its answers may be saved. If one is not, it waits, and is not sent in a circle."""
    other = await more(labelled)
    batch = await new_batch(labelled, other, running=True)
    await limit(batch, COST)
    await labelled.deliver("ast")
    await labelled.label()
    assert await is_at_its_limit(batch)
    await other.deliver("ast")
    [semantic] = await other.steps("semantic")
    assert await send(other, broker) == 1 and broker.messages == [semantic.id]
    assert (await other.label()).error_kind == "spending_limit"
    assert other.client.asked == []
    assert await send(other, broker) == 0


async def test_who_waits_for_the_limit_waits_for_no_service(
    labelled: Labelled, new_batch, session_factory
) -> None:
    """Also before it was tried: nothing is given up after 24 hours."""
    rules = BreakerRules()
    batch = await new_batch(labelled, running=True)
    await labelled.deliver("ast")
    await labelled.set_step("semantic", created_at=ago(2 * DAY), available_at=ago(2 * DAY))
    async with session_factory() as s:
        await s.execute(sqlalchemy.text(
            "UPDATE processing_batch SET status = 'paused', pause_reason = 'spending_limit', "
            "resumed_at = NULL WHERE id = :id"), {"id": batch.id})
        await HealthRepository(s, rules).failed(
            Service.AZURE_OPENAI, retry_after=3600, error="down")
        row = await s.get(ServiceHealth, Service.AZURE_OPENAI)
        assert row is not None
        row.unavailable_since = ago(2 * DAY)
        await s.commit()
    assert await stop_waiting_steps(labelled.sf, labelled.resolver, rules) == 0


# --- what an admin sees --------------------------------------------------------------------------


async def test_the_routes_say_what_ocr_will_cost_and_why_it_stopped(
    make_client, admin, started, session_factory
) -> None:
    async with make_client(admin) as client:
        company = await create_company(client)
        batch = await create_batch(client, spending_limit_inr=5)
        assert batch["estimated_ocr_inr"] == 0
        one = f"{BATCHES}/{batch['id']}"
        r = await upload(client, company["id"], batch_id=batch["id"])
        doc_id = r.json()["report"]["doc_id"]
        assert (await client.get(one)).json()["estimated_ocr_inr"] == 500
        listed = (await client.get(BATCHES, params={"limit": 1})).json()["batches"]
        assert [(b["id"], b["estimated_ocr_inr"]) for b in listed] == [(batch["id"], 500)]
        assert (await client.post(f"{one}/start")).status_code == 200
        async with session_factory() as s:
            await s.execute(sqlalchemy.text(
                "UPDATE processing_run SET cost_inr = 5.005 WHERE batch_id = :id"),
                {"id": batch["id"]})
            await s.execute(sqlalchemy.text(
                "UPDATE processing_batch SET status = 'paused', "
                "pause_reason = 'spending_limit' WHERE id = :id"), {"id": batch["id"]})
            await s.commit()
        shown = (await client.get(f"/api/v1/reports/{doc_id}/processing")).json()
        assert (shown["state"], shown["ahead"]) == ("waiting", None)
        assert shown["message"] == (
            'Waiting: the Batch "Ten banks" has reached its spending limit')

        refused = await client.post(f"{one}/resume")
        assert refused.status_code == 409 and refused.json()["reason"] == "spending_limit"
        assert "Raise the limit to more than INR 5.01" in refused.json()["detail"]
        assert (await client.patch(one, json={"spending_limit_inr": 6})).status_code == 200
        r = await client.post(f"{one}/resume")
        assert (r.status_code, r.json()["status"], r.json()["pause_reason"]) == (
            200, "running", None)
