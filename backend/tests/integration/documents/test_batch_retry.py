"""A Retry from a Batch, and from the page of a Report that is in one, over HTTP on a real
Postgres (E2 spec §7, §9). The steps are written down as a worker leaves them."""

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy

from fdi.modules.documents import REGISTRY, DagResolver
from fdi.modules.documents.models import Document
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.batches import retry_report
from fdi.modules.documents.services.report_retry import AcceptedCost
from tests.integration.documents.test_batches import BATCHES, admin, create_batch  # noqa: F401
from tests.integration.documents.test_processing_api import (  # noqa: F401
    FAILED,
    GAPS,
    nothing_is_sent,
    press,
    processing,
    queued,
    read,
    report,
    runs,
)

# ruff: noqa: F811 -- pytest's fixtures are imported, and named as parameters

pytestmark = pytest.mark.integration


class InBatch:
    """A Report that the Batch has read for 5 rupees: a section is missing, and one free step
    stopped. The Batch has finished."""

    def __init__(self, session_factory: Any, client: Any, doc_id: str, batch_id: str) -> None:
        self.sf, self.client, self.doc_id = session_factory, client, doc_id
        self.one = f"{BATCHES}/{batch_id}"

    async def seen(self) -> dict[str, Any]:
        r = await self.client.get(self.one)
        assert r.status_code == 200, r.text
        return r.json()

    async def press(self, **agreed: object) -> Any:
        return await self.client.post(f"{self.one}/reports/{self.doc_id}/retry", json=agreed)

    async def press_at_the_cost_shown(self) -> Any:
        [shown] = (await self.seen())["reports"]
        cost = shown["processing"]["retry_cost_inr"]
        return await self.press(**(
            {"accept_unknown_cost": True} if cost is None else {"accepted_cost_inr": cost}))

    async def end_run(self, *, cost: int) -> None:
        """What is open of the Report ends, and had cost so much."""
        async with self.sf() as s:
            steps = StepRepository(s)
            run = await steps.open_run(self.doc_id)
            assert run is not None
            await steps.add_cost(run.id, Decimal(cost))
            await s.execute(sqlalchemy.text(
                "UPDATE stage_run SET status = 'done', output_hash = 'out', input_hash = 'in', "
                "stage_version = 1, artifact_key = 'k' "
                "WHERE processing_run_id = :run"), {"run": run.id})
            await steps.close_run(run, "complete")
            await s.commit()


@pytest.fixture
async def batch(make_client: Any, admin: Any, session_factory: Any, report: str) -> Any:
    run_id = await read(session_factory, report, but={"semantic": GAPS, "quality": FAILED})
    async with make_client(admin) as client:
        batch_id = (await create_batch(client))["id"]
        async with session_factory() as s:
            await s.execute(sqlalchemy.text(
                "UPDATE processing_batch SET status = 'finished', finished_at = now() "
                "WHERE id = :batch"), {"batch": batch_id})
            await s.execute(sqlalchemy.text(
                "UPDATE processing_run SET batch_id = :batch, batch_doc_id = doc_id, "
                "cost_inr = 5 WHERE id = :run"), {"batch": batch_id, "run": run_id})
            await s.commit()
        yield InBatch(session_factory, client, report, batch_id)


async def test_retry_from_the_batch_reopens_it_and_spends_its_money(batch: InBatch) -> None:
    before = await batch.seen()
    [shown] = before["reports"]
    assert shown["processing"]["can_retry"] and shown["failures"] == [
        {"step": "quality", "kind": "timed_out"}]
    refused = await batch.press()
    assert refused.status_code == 409 and refused.json()["reason"] == "cost_not_accepted"
    assert refused.json()["processing"]["can_retry"]
    assert (await batch.seen())["status"] == "finished"

    r = await batch.press_at_the_cost_shown()
    assert r.status_code == 202, r.text
    assert not r.json()["can_retry"]
    assert await queued(batch.sf, batch.doc_id) == ["quality", "semantic"]
    first, retry = await runs(batch.sf, batch.doc_id)
    assert (retry.batch_id, retry.retry_of) == (first.batch_id, first.id)
    now = await batch.seen()
    assert (now["status"], now["finished_at"]) == ("running", None)
    assert now["outcomes"]["unfinished"] == 1 and now["outcomes"]["with_gaps"] == 0

    assert (await batch.press()).status_code == 202, "all of it is asked for already"
    assert len(await runs(batch.sf, batch.doc_id)) == 2
    elsewhere = await press(batch.client, batch.doc_id)
    assert elsewhere.status_code == 409 and elsewhere.json()["reason"] == "in_batch"
    assert "Ten banks" in elsewhere.json()["detail"]

    await batch.end_run(cost=7)
    after = await batch.seen()
    assert (after["status"], after["spent_inr"]) == ("finished", 12)
    assert after["outcomes"] == {
        "unfinished": 0, "complete": 1, "with_gaps": 0, "stopped": 0, "cancelled": 0}
    [shown] = after["reports"]
    assert (shown["outcome"], shown["cost_inr"], shown["failures"]) == ("complete", 12, [])
    assert shown["minutes"] is not None
    async with batch.sf() as s:
        retried = await s.scalar(sqlalchemy.text(
            "SELECT count(*) FROM audit_event WHERE subject_id = :id "
            "AND action = 'batch.report_retried'"), {"id": after["id"]})
    assert retried == 1


async def test_retry_from_the_report_page_does_not(batch: InBatch) -> None:
    assert (await press(batch.client, batch.doc_id)).status_code == 202
    _, retry = await runs(batch.sf, batch.doc_id)
    assert retry.batch_id is None
    busy = await batch.press(accept_unknown_cost=True, accepted_cost_inr=1e6)
    assert busy.status_code == 409 and busy.json()["reason"] == "being_processed"
    await batch.end_run(cost=7)
    seen = await batch.seen()
    assert (seen["status"], seen["spent_inr"]) == ("finished", 5)
    assert seen["outcomes"]["with_gaps"] == 1
    assert seen["reports"][0]["processing"]["cost_inr"] == 12, "the Report's own cost is all of it"


async def test_a_retry_in_a_paused_batch_says_what_it_waits_for(batch: InBatch) -> None:
    async with batch.sf() as s:
        await s.execute(sqlalchemy.text(
            "UPDATE processing_batch SET status = 'paused', pause_reason = 'person', "
            "finished_at = NULL WHERE id = :id"), {"id": batch.one.rsplit("/", 1)[1]})
        await s.commit()
    r = await batch.press_at_the_cost_shown()
    assert r.status_code == 202, r.text
    assert r.json()["message"] == 'Waiting: the Batch "Ten banks" is paused'
    assert (await batch.seen())["status"] == "paused"
    shown = (await batch.client.get(processing(batch.doc_id))).json()
    assert (shown["state"], shown["ahead"], shown["can_retry"]) == ("waiting", None, False)


@pytest.fixture
async def last(batch: InBatch) -> InBatch:
    """Another Report, whose Processing run is the last one the Batch waits for."""
    doc_id, batch_id = str(uuid.uuid4()), batch.one.rsplit("/", 1)[1]
    async with batch.sf() as s:
        s.add(Document(id=doc_id, checksum=uuid.uuid4().hex, filename="b.pdf", doc_key=doc_id,
                       version=1, link_status="linked"))
        await s.commit()
    run_id = await read(batch.sf, doc_id, steps=("ocr",), but={"ocr": {"status": "running"}})
    async with batch.sf() as s:
        await s.execute(sqlalchemy.text(
            "UPDATE processing_run SET batch_id = :batch, batch_doc_id = doc_id "
            "WHERE id = :run"), {"batch": batch_id, "run": run_id})
        await s.execute(sqlalchemy.text(
            "UPDATE processing_batch SET status = 'running', finished_at = NULL "
            "WHERE id = :batch"), {"batch": batch_id})
        await s.commit()
    return InBatch(batch.sf, batch.client, doc_id, batch_id)


async def still_waits(task: asyncio.Task[Any]) -> None:
    await asyncio.sleep(1)
    assert not task.done(), "it waits for the Batch"


async def goes_on_until_the_retry_ends(batch: InBatch) -> None:
    seen = await batch.seen()
    assert (seen["status"], seen["finished_at"]) == ("running", None)
    assert seen["outcomes"]["unfinished"] == 1 and seen["outcomes"]["complete"] == 1
    await batch.end_run(cost=1)
    assert (await batch.seen())["status"] == "finished"


async def test_a_retry_while_the_last_run_ends_opens_the_batch_again(
    batch: InBatch, last: InBatch
) -> None:
    async with batch.sf() as ending:
        steps = StepRepository(ending)
        run = await steps.open_run(last.doc_id)
        assert run is not None
        await steps.close_run(run, "complete")
        pressed = asyncio.create_task(batch.press(accept_unknown_cost=True, accepted_cost_inr=1e6))
        await still_waits(pressed)
        await ending.commit()
    answer = await asyncio.wait_for(pressed, 30)
    assert answer.status_code == 202, answer.text
    await goes_on_until_the_retry_ends(batch)


async def test_the_last_run_that_ends_during_a_retry_does_not_finish_the_batch(
    batch: InBatch, last: InBatch
) -> None:
    state = batch.client._transport.app.state
    async with batch.sf() as retrying:
        owner = await retrying.scalar(sqlalchemy.text(
            "SELECT owner_id FROM processing_batch WHERE id = :id"),
            {"id": batch.one.rsplit("/", 1)[1]})
        retry = await retry_report(
            retrying, DagResolver(REGISTRY.all()), state.report_statuses,
            batch.one.rsplit("/", 1)[1], batch.doc_id, user_id=owner,
            accepted=AcceptedCost(inr=1e6, unknown=True))
        assert retry.created
        ending = asyncio.create_task(last.end_run(cost=0))
        await still_waits(ending)
        await retrying.commit()
    await asyncio.wait_for(ending, 30)
    await goes_on_until_the_retry_ends(batch)


async def test_what_the_batch_does_not_have_is_not_retried_from_it(batch: InBatch) -> None:
    other = f"{BATCHES}/{(await create_batch(batch.client))['id']}"
    for url in (f"{other}/reports/{batch.doc_id}/retry", f"{BATCHES}/none/reports/x/retry"):
        assert (await batch.client.post(url)).status_code == 404


async def test_a_batch_without_room_is_not_opened_again_for_what_costs_money(
    batch: InBatch
) -> None:
    """It has spent 5. What was asked for is not queued either."""
    r = await batch.client.patch(batch.one, json={"spending_limit_inr": 5})
    assert r.status_code == 200, r.text
    refused = await batch.press_at_the_cost_shown()
    assert refused.status_code == 409 and refused.json()["reason"] == "spending_limit"
    assert "Raise the limit to INR 5.01 to retry the Report" in refused.json()["detail"]
    assert await queued(batch.sf, batch.doc_id) == []
    assert (await batch.seen())["status"] == "finished"

    await batch.client.patch(batch.one, json={"spending_limit_inr": 6})
    assert (await batch.press_at_the_cost_shown()).status_code == 202
    assert (await batch.seen())["status"] == "running"
