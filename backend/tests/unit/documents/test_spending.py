"""What a Batch may still spend, over the real SQL on SQLite (E2 spec §7). On Postgres, with
its locks, in tests/integration/documents/test_batch_spending.py."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy

from fdi.modules.documents.domain.batch import BatchStatus, PauseReason
from fdi.modules.documents.domain.ocr_operation import OcrState
from fdi.modules.documents.models import OcrOperation, ProcessingBatch, ProcessingRun
from fdi.modules.documents.repositories.batches import BatchRepository
from fdi.modules.documents.repositories.ocr import OcrOperationRepository
from fdi.modules.documents.repositories.status import StatusRepository
from fdi.modules.documents.services import batches, spending
from fdi.modules.documents.services.spending import PdfCost
from fdi.modules.usage.models import OcrUsageEvent
from tests.unit.documents.test_status_repository import (  # noqa: F401
    ANY_COST,
    Database,
    db,
    from_batch,
    no_clock,
    queued,
    read_in_a_batch,
)

# ruff: noqa: F811 -- pytest's fixtures are imported, and named as parameters

STILL = {"finished_at": None, "outcome": None}
PDF = PdfCost(pages=1, inr=Decimal(1))


@pytest.fixture(autouse=True)
def audited(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Its table is not on this database."""
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(spending, "record_audit", lambda s, **event: events.append(event))
    return events


def reading(db: Database, doc_id: str, *, batch: str | None, cost: str = "0",
            stage: str = "ocr") -> str:
    """A Report whose open run is at this step. Returns the step."""
    db.report(doc_id)
    db.run(doc_id, f"run-{doc_id}", batch_id=batch, batch_doc_id=doc_id if batch else None,
           cost_inr=Decimal(cost), **STILL)
    return db.step(doc_id, stage, "running", 0, run=f"run-{doc_id}")


def sent(db: Database, doc_id: str, step: str, *, pages: int | None = 10, price: str = "1",
         state: str = "accepted", charged: int | None = None) -> OcrOperation:
    """`charged`: the pages it was counted with already, as an estimate."""
    operation = OcrOperation(
        id=f"op-{doc_id}-{state}", doc_id=doc_id, stage_run_id=step, pages=pages, state=state,
        token="t", page_price_inr=Decimal(price), azure_model="m", repeat_allowed=False,
        submitted_at=datetime.now(UTC), updated_at=datetime.now(UTC))
    db.add(operation)
    if charged is not None:
        db.add(OcrUsageEvent(id=operation.id, doc_id=doc_id, stage_run_id=step,
                             page_count=charged, azure_model="m", duration_ms=1, uncertain=True))
    db.sync.flush()
    return operation


async def room(db: Database) -> Decimal:
    return (await BatchRepository(db).rooms(["b"]))["b"]  # type: ignore[arg-type]


async def why(db: Database, step: str, *, pdf: PdfCost | None = None) -> str | None:
    return await spending.why_stop(db, step, pdf=pdf)  # type: ignore[arg-type]


async def test_the_room_is_what_neither_was_spent_nor_is_being_read(db: Database) -> None:
    db.batch("b", "running")  # its limit is 100
    assert await room(db) == 100
    db.report("old")
    db.run("old", "ended", batch_id="b", cost_inr=Decimal("20.0001"))
    one = reading(db, "one", batch="b", cost="5")
    sent(db, "one", one, pages=30)
    sent(db, "over", reading(db, "over", batch="b"), pages=99, state="collected")
    sent(db, "two", reading(db, "two", batch="b"), pages=7, price="0.5", state="submitting")
    sent(db, "else", reading(db, "else", batch=None, cost="50"), pages=40)
    assert await room(db) == Decimal("41.4999")


async def test_an_unreadable_page_count_is_500_pages(db: Database) -> None:
    db.batch("b", "running")
    sent(db, "one", reading(db, "one", batch="b"), pages=None, price="0.1")
    assert await room(db) == 50


async def test_what_was_charged_while_it_is_open_counts_once(db: Database) -> None:
    db.batch("b", "running")
    sent(db, "one", reading(db, "one", batch="b", cost="10"), pages=10, charged=10)
    assert await room(db) == 90


async def test_whoever_sent_a_pdf_pays_for_it(db: Database) -> None:
    """An everyday run sent it and was ended by hand. The Batch only collects the result."""
    db.batch("b", "running")
    operation = sent(db, "one", reading(db, "one", batch=None), pages=10)
    everyday = await db.get(ProcessingRun, "run-one")
    everyday.finished_at, everyday.outcome = everyday.requested_at, "stopped"
    db.run("one", "in-batch", at=9, batch_id="b", batch_doc_id="one", **STILL)
    assert await room(db) == 100
    await OcrOperationRepository(db).end(operation, OcrState.COLLECTED)  # type: ignore[arg-type]
    for run, cost in (("run-one", 10), ("in-batch", 0)):
        assert (await db.get(ProcessingRun, run, populate_existing=True)).cost_inr == cost
    assert await room(db) == 100


@pytest.mark.parametrize("pages", [3, 12])
async def test_a_result_that_comes_after_its_estimate_corrects_the_cost(
    db: Database, pages: int
) -> None:
    db.batch("b", "running")
    operation = sent(db, "one", reading(db, "one", batch="b", cost="10"), pages=10, charged=10)
    operations = OcrOperationRepository(db)  # type: ignore[arg-type]
    await operations.charge_unfinished("one")
    assert await room(db) == 90, "counted already"
    operation.pages = pages
    await operations.end(operation, OcrState.COLLECTED)
    assert await room(db) == 100 - pages
    event = await db.get(OcrUsageEvent, operation.id, populate_existing=True)
    assert (event.page_count, event.uncertain) == (pages, False)


# --- may it go on? ----------------------------------------------------------------------------


async def test_no_call_starts_at_the_limit(db: Database, audited: list[dict[str, Any]]) -> None:
    db.batch("b", "running")
    step = reading(db, "one", batch="b", cost="99.9999", stage="semantic")
    assert await why(db, step) is None
    run = await db.get(ProcessingRun, "run-one")
    run.cost_inr = Decimal(100)
    db.sync.flush()
    for _ in range(2):
        assert await why(db, step) == "spending_limit"
    batch = await db.get(ProcessingBatch, "b")
    assert (batch.status, batch.pause_reason) == ("paused", "spending_limit")
    [event] = audited
    assert (event["action"], event["actor_kind"], event["user_id"], event["subject_id"]) == (
        "batch.paused", "system", None, "b")
    assert event["details"] == {
        "reason": "spending_limit", "spending_limit_inr": "100.0000", "room_inr": "0.0000"}


async def test_a_pdf_is_sent_only_if_its_estimate_fits(db: Database) -> None:
    """It is on record already when this is asked."""
    db.batch("b", "running")
    one = reading(db, "one", batch="b", cost="40")
    sent(db, "one", one, pages=60)
    assert await why(db, one, pdf=PDF) is None, "it reaches the limit and does not pass it"
    two = reading(db, "two", batch="b")
    sent(db, "two", two, pages=1)
    assert await why(db, two, pdf=PDF) == "spending_limit"


async def test_the_audit_log_says_which_pdf_did_not_fit(
    db: Database, audited: list[dict[str, Any]]
) -> None:
    db.batch("b", "running")
    one = reading(db, "one", batch="b", cost="97")
    sent(db, "one", one, pages=6)
    assert await why(db, one, pdf=PdfCost(pages=6, inr=Decimal(6))) == "spending_limit"
    [event] = audited
    assert event["details"] == {
        "reason": "spending_limit", "spending_limit_inr": "100.0000", "room_inr": "3.0000",
        "pages": 6, "needed_inr": "6.0000"}


async def test_a_pause_by_a_person_stays_one(
    db: Database, audited: list[dict[str, Any]]
) -> None:
    db.batch("b", "paused")
    step = reading(db, "one", batch="b", cost="100", stage="semantic")
    assert await why(db, step) == "paused"
    assert (await db.get(ProcessingBatch, "b")).pause_reason == "person" and not audited


async def test_an_everyday_step_has_no_limit(db: Database) -> None:
    assert await why(db, reading(db, "one", batch=None, cost="1000")) is None


# --- what is held back ------------------------------------------------------------------------


async def test_the_limit_holds_back_only_what_has_to_pay(db: Database) -> None:
    """Which that is a step finds out by itself, once."""
    db.batch("b", "paused")
    db.report("a")
    db.run("a", "run", batch_id="b", **STILL)
    free = db.step("a", "quality", "queued", 0, run="run")
    tries = db.step("a", "fog_mapping", "queued", 1, run="run")
    pays = db.step("a", "semantic", "queued", 2, run="run", error_kind="spending_limit")
    repository = BatchRepository(db)  # type: ignore[arg-type]
    assert [await repository.holds(s) for s in (free, tries, pays)] == [True, True, True]
    batch = await db.get(ProcessingBatch, "b")
    batch.pause_reason = PauseReason.SPENDING_LIMIT
    db.sync.flush()
    assert [await repository.holds(s) for s in (free, tries, pays)] == [False, False, True]
    batch.status, batch.pause_reason = BatchStatus.RUNNING, None
    db.sync.flush()
    assert not await repository.holds(pays)


async def test_what_is_free_in_a_batch_at_its_limit_goes_first(db: Database) -> None:
    db.batch("limit", "paused")
    (await db.get(ProcessingBatch, "limit")).pause_reason = "spending_limit"
    db.batch("b", "running")
    for at, (doc_id, batch, stage) in enumerate((
            ("pays", "limit", "semantic"), ("free", "limit", "quality"), ("last", "b", "ocr"))):
        db.report(doc_id)
        db.run(doc_id, f"run-{doc_id}", at=at, batch_id=batch, **STILL)
        db.step(doc_id, stage, "queued", at, run=f"run-{doc_id}")
    found = await StatusRepository(db).reports(["free", "last"])  # type: ignore[arg-type]
    assert {doc_id: rows.ahead for doc_id, rows in found.items()} == {"free": 0, "last": 1}
    ref = found["free"].runs[0].batch
    assert ref is not None and ref.at_limit and not ref.held


# --- going on ---------------------------------------------------------------------------------


async def test_a_batch_without_room_is_not_resumed(db: Database) -> None:
    db.batch("b", "paused")
    batch = await db.get(ProcessingBatch, "b")
    batch.pause_reason = "spending_limit"
    sent(db, "one", reading(db, "one", batch="b", cost="90.5"), pages=10)
    with pytest.raises(batches.LimitReached, match=r"INR 100\.50 of its limit of INR 100\.00"):
        await batches.resume_batch(db, "b")  # type: ignore[arg-type]
    await batches.change_batch(  # type: ignore[arg-type]
        db, "b", name=None, spending_limit_inr=Decimal("100.5"))
    with pytest.raises(batches.LimitReached, match=r"to INR 100\.51 to resume it"):
        await batches.resume_batch(db, "b")  # type: ignore[arg-type]
    await batches.change_batch(  # type: ignore[arg-type]
        db, "b", name=None, spending_limit_inr=Decimal("100.51"))
    await batches.resume_batch(db, "b")  # type: ignore[arg-type]
    assert batch.status == "running"


def waits_for_the_limit(db: Database, doc_id: str, needs: str | None, *, at: int = 0,
                        stage: str = "ocr") -> None:
    """Its step was tried and had to pay: a PDF, so much."""
    db.report(doc_id)
    db.run(doc_id, f"run-{doc_id}", at=at, batch_id="b", batch_doc_id=doc_id, **STILL)
    db.step(doc_id, stage, "queued", at, run=f"run-{doc_id}", error_kind="spending_limit",
            gaps={"needs_inr": needs} if needs else None)


async def missing(db: Database) -> Decimal | None:
    return (await spending.missing_inr(db, ["b"])).get("b")  # type: ignore[arg-type]


async def test_a_batch_is_not_resumed_for_a_pdf_that_does_not_fit(db: Database) -> None:
    """It is the next to be sent. That a later one fits is no help."""
    db.batch("b", "paused")
    batch = await db.get(ProcessingBatch, "b")
    batch.pause_reason = "spending_limit"
    db.report("old")
    db.run("old", "ended", batch_id="b", cost_inr=Decimal("90.005"))
    waits_for_the_limit(db, "small", "6.0000", at=2)
    waits_for_the_limit(db, "large", "40.0000", at=1)
    assert await missing(db) == Decimal("30.01"), "rounded up"
    with pytest.raises(batches.LimitReached, match=(
            r"cost INR 40\.00.*INR 9\.99 left.*to INR 130\.01 to resume it")) as refused:
        await batches.resume_batch(db, "b")  # type: ignore[arg-type]
    assert refused.value.missing_inr == Decimal("30.01")
    await batches.change_batch(  # type: ignore[arg-type]
        db, "b", name=None, spending_limit_inr=Decimal("130.01"))
    assert await missing(db) is None
    await batches.resume_batch(db, "b")  # type: ignore[arg-type]
    assert batch.status == "running"


async def test_a_large_pdf_waits_for_the_questions_before_it(db: Database) -> None:
    """Those cost little, and go first."""
    db.batch("b", "paused")
    batch = await db.get(ProcessingBatch, "b")
    batch.pause_reason = "spending_limit"
    waits_for_the_limit(db, "large", "400.0000", at=2)
    waits_for_the_limit(db, "asks", None, at=1, stage="semantic")
    assert await missing(db) is None
    await batches.resume_batch(db, "b")  # type: ignore[arg-type]
    assert batch.status == "running"


async def test_a_person_s_pause_without_room_ends_at_the_limit(db: Database) -> None:
    """What is free goes on; what it held back did not wait for anything meanwhile."""
    db.batch("b", "paused")
    batch = await db.get(ProcessingBatch, "b")
    waits_for_the_limit(db, "large", "400.0000")
    free = db.step("large", "quality", "queued", 1, run="run-large")
    repository = BatchRepository(db)  # type: ignore[arg-type]
    assert await repository.holds(free)
    assert await batches.resume_batch(db, "b") == 300  # type: ignore[arg-type]
    assert (batch.status, batch.pause_reason) == ("paused", "spending_limit")
    assert batch.resumed_at is not None and not await repository.holds(free)
    with pytest.raises(batches.LimitReached):
        await batches.resume_batch(db, "b")  # type: ignore[arg-type]


async def test_what_is_missing_when_only_questions_wait(db: Database) -> None:
    """What those cost nobody knows: there has to be some room."""
    db.batch("b", "paused")
    waits_for_the_limit(db, "asks", None, stage="semantic")
    assert await missing(db) is None
    run = await db.get(ProcessingRun, "run-asks")
    for cost, more in (("99.9999", None), ("100", "0.01"), ("100.5", "0.51")):
        run.cost_inr = Decimal(cost)
        db.sync.flush()
        assert await missing(db) == (Decimal(more) if more else None)


async def test_a_pdf_that_no_longer_waits_is_not_missed(db: Database) -> None:
    db.batch("b", "paused")
    waits_for_the_limit(db, "one", "400.0000")
    assert await missing(db) == 300
    run = await db.get(ProcessingRun, "run-one")
    run.finished_at, run.outcome, run.doc_id = run.requested_at, "cancelled", None
    db.sync.flush()
    assert await missing(db) is None


@pytest.mark.parametrize("doc_id", ["free", "asks"])
async def test_a_person_s_pause_at_the_limit_holds_everything(db: Database, doc_id: str) -> None:
    db.batch("b", "paused")
    batch = await db.get(ProcessingBatch, "b")
    batch.pause_reason = "spending_limit"
    db.report(doc_id)
    db.run(doc_id, "run", batch_id="b", **STILL)
    step = db.step(doc_id, "quality" if doc_id == "free" else "semantic", "queued", 0, run="run")
    repository = BatchRepository(db)  # type: ignore[arg-type]
    assert not await repository.holds(step)
    assert await batches.pause_batch(db, "b") is True  # type: ignore[arg-type]
    assert (batch.status, batch.pause_reason) == ("paused", "person")
    assert await repository.holds(step)
    with pytest.raises(batches.BatchRefused, match="is paused"):
        await batches.pause_batch(db, "b")  # type: ignore[arg-type]
    await batches.resume_batch(db, "b")  # type: ignore[arg-type]
    assert await batches.pause_batch(db, "b") is False  # type: ignore[arg-type]


@pytest.mark.usefixtures("no_clock")
async def test_a_retry_that_costs_money_does_not_reopen_a_batch_without_room(
    db: Database
) -> None:
    read_in_a_batch(db)
    batch = await db.get(ProcessingBatch, "b")
    batch.spending_limit_inr = Decimal(5)
    with pytest.raises(batches.LimitReached, match="to INR 5.01 to retry"):
        await from_batch(db)
    assert batch.status == "finished"


@pytest.mark.usefixtures("no_clock")
async def test_a_free_retry_reopens_it_all_the_same(db: Database) -> None:
    db.batch("b")
    db.report("a")
    db.run("a", "first", batch_id="b", batch_doc_id="a", cost_inr=100)
    db.read("a", "first", but={"quality": {"status": "failed", "error_kind": "timed_out"}})
    await from_batch(db, accepted=ANY_COST)
    assert (await db.get(ProcessingBatch, "b")).status == "running"
    assert await queued(db) == ["quality"]


# --- what OCR will cost -----------------------------------------------------------------------


async def test_ocr_is_estimated_for_what_was_not_read(db: Database) -> None:
    db.batch("b", "running")
    db.report("new")
    db.report("read")
    db.step("read", "ocr", "done", 0, run=None)
    lost = reading(db, "lost", batch="b")
    sent(db, "lost", lost, pages=12, state="uncertain", charged=12)
    sent(db, "now", reading(db, "now", batch="b"), pages=8, price="2")
    sent(db, "counted", reading(db, "counted", batch="b"), pages=9, charged=9)

    async def estimate(*doc_ids: str) -> Decimal:
        return sum((await OcrOperationRepository(db).estimates(  # type: ignore[arg-type]
            doc_ids, page_price_inr=Decimal("0.5"))).values(), Decimal(0))

    assert await estimate() == 0
    assert await estimate("new") == 250, "nobody has counted its pages"
    assert await estimate("read") == await estimate("counted") == 0
    assert await estimate("lost") == 6, "as many pages as when it was sent before"
    assert await estimate("now") == 16, "at the price it was sent at"
    assert await estimate("new", "read", "lost", "now", "counted") == 272


@pytest.mark.parametrize(("status", "requested", "costs"), [
    ("queued", [], 7), ("running", [], 7), ("failed", ["ocr"], 0), (None, ["ocr"], 7),
    (None, ["semantic"], 0)])
async def test_a_report_that_is_read_again_costs_that_again(
    db: Database, status: str | None, requested: list[str], costs: int
) -> None:
    """Its first result is lost, say. Its pages are known by now."""
    db.batch("b", "running")
    db.report("one")
    db.run("one", "first")
    sent(db, "one", db.step("one", "ocr", "done", 0, run="first"), pages=7, state="collected",
         charged=7)
    db.run("one", "again", at=60, batch_id="b", requested_steps=requested, **STILL)
    if status is not None:
        db.step("one", "ocr", status, 61, run="again")
    assert await estimates(db, "b") == {"b": costs}


async def estimates(db: Database, *batch_ids: str) -> dict[str, Decimal]:
    return await spending.estimates_inr(
        db, batch_ids, page_price_inr=Decimal(1))  # type: ignore[arg-type]


async def test_many_batches_are_estimated_with_as_many_queries_as_one(db: Database) -> None:
    for n in range(4):
        db.batch(f"b{n}", "running")
        for m in range(n):
            doc_id = f"r{n}{m}"
            sent(db, doc_id, reading(db, doc_id, batch=f"b{n}"), pages=n)
    asked: list[str] = []
    sqlalchemy.event.listen(db.sync.get_bind(), "before_cursor_execute",
                            lambda c, cursor, statement, *_: asked.append(statement))
    assert await estimates(db, "b1") == {"b1": 1}
    alone = len(asked)
    assert await estimates(db, "b0", "b1", "b2", "b3") == {"b0": 0, "b1": 1, "b2": 4, "b3": 9}
    assert len(asked) == 2 * alone and alone <= 3


async def test_reports_still_to_be_read_are_found_by_batch(db: Database) -> None:
    db.batch("b", "running")
    db.batch("other", "running")
    reading(db, "one", batch="b")
    reading(db, "two", batch="b")
    reading(db, "three", batch="other")
    db.report("over")
    db.run("over", "ended", batch_id="b")
    found = await BatchRepository(db).unfinished_reports(["b", "other"])  # type: ignore[arg-type]
    assert {batch: sorted(docs) for batch, docs in found.items()} == {
        "b": ["one", "two"], "other": ["three"]}

