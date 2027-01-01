"""The OCR of a Report, on Postgres and MinIO (E2 spec §6.2): a PDF that Azure accepted is
not sent again, one that may have been charged for is sent once more, and every charge is
counted once.

The rules are also covered without a database, in tests/unit/documents/test_ocr_operations.py,
and the client in tests/unit/test_azure_ocr_client.py."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy
from sqlalchemy import func, select

from fdi.infrastructure.ocr.errors import OcrUncertain
from fdi.modules.documents import (
    DocumentRepository,
    RegistryRepository,
    intake_document,
    request_processing,
    sweep_lost_steps,
)
from fdi.modules.documents.domain.lanes import Lanes
from fdi.modules.documents.models import OcrOperation, ProcessingRun, ServiceHealth, StageRun
from fdi.modules.documents.pipeline import step as step_module
from fdi.modules.documents.pipeline.failures import BreakerRules
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.services.outages import stop_waiting_steps
from fdi.modules.documents.stages.ocr import OcrStage
from fdi.modules.usage.models import OcrUsageEvent
from tests.harness.processing.report import REPORT_PDF
from tests.integration.documents.test_dispatching import ago
from tests.integration.documents.test_leased_steps import Report, Stage, proxied
from tests.integration.documents.test_step_retries import _nothing_left_open  # noqa: F401
from tests.unit.documents.test_ocr_operations import Azure, Killed, http, nothing, raising

pytestmark = pytest.mark.integration

ESTIMATE = 6  # the pages of REPORT_PDF; `Azure` reads 3. One costs INR 1.


@pytest.fixture(autouse=True)
async def _every_service_is_there(session_factory: Any) -> AsyncIterator[None]:
    """Its rows belong to no Report, and the failures here would add up."""
    yield
    async with session_factory() as s:
        await s.execute(sqlalchemy.delete(ServiceHealth))
        await s.commit()


class Scanned(Report):
    """ocr -> after, where `ocr` is the real stage."""

    def __init__(self, session_factory: Any, store: Any, database_url: str) -> None:
        super().__init__(session_factory, store, database_url)
        self.azure = Azure()
        self.stages = {"after": Stage("after", "ocr")}
        self.registry = StageRegistry()
        for stage in (OcrStage(), self.stages["after"]):
            self.registry.register(stage)
        self.resolver = DagResolver(self.registry.all())

    async def create(self) -> "Scanned":
        document = await intake_document(
            pdf=REPORT_PDF + b"%% " + self.id.encode() + b"\n", filename="r.pdf",
            doc_key=self.id, content_type="application/pdf", session_factory=self.sf,
            store=self.store)
        self.id = document.id
        return self

    async def read(self, *, database_url: str | None = None, lease_seconds: int = 120,
                   running_limit: int | None = None) -> str:
        """Deliver `ocr`, due or waiting; how this attempt ended."""
        await self.retry_now("ocr")
        step_id = (await self.steps("ocr"))[-1].id
        await asyncio.wait_for(run_step(
            step_id, session_factory=self.sf, store=self.store, registry=self.registry,
            resolver=self.resolver, services={"ocr": self.azure},
            database_url=database_url or self.database_url, lease_seconds=lease_seconds,
            azure_model="prebuilt-layout",
            lanes=Lanes(running_limit) if running_limit else None), timeout=90)
        step = next((s for s in await self.steps("ocr") if s.id == step_id), None)
        return "deleted" if step is None else step.error_kind or step.status

    async def retry(self, stage: str) -> None:
        """A person presses Retry for this step."""
        last = await self.run()
        async with self.sf() as s:
            await request_processing(s, self.resolver, doc_id=self.id, from_stage=stage,
                                     retry_of=last.id)
            await s.commit()

    async def killed(self) -> None:
        with pytest.raises(Killed):
            await self.read()
        await self.lose_worker()

    async def lose_worker(self) -> None:
        """Its heartbeat stops, and the sweep finds it."""
        await self.set_step("ocr", heartbeat_at=ago(121))
        async with self.sf() as s:
            assert await sweep_lost_steps(s, 120, resolver=self.resolver) == 1
            await s.commit()

    async def is_waiting(self) -> bool:
        return (await self.steps("ocr"))[-1].status == "queued"

    async def operations(self) -> list[OcrOperation]:
        async with self.sf() as s:
            return list(await s.scalars(
                select(OcrOperation).where(OcrOperation.doc_id == self.id)
                .order_by(OcrOperation.submitted_at)))

    async def states(self) -> list[str]:
        return [o.state for o in await self.operations()]

    async def charged(self) -> tuple[list[tuple[int, bool]], Decimal]:
        """(pages, uncertain) of each charge, and the cost of all its Processing runs."""
        async with self.sf() as s:
            events = (await s.execute(
                select(OcrUsageEvent.page_count, OcrUsageEvent.uncertain)
                .where(OcrUsageEvent.doc_id == self.id).order_by(OcrUsageEvent.created_at)
            )).all()
            cost = await s.scalar(select(func.sum(ProcessingRun.cost_inr))
                                  .where(ProcessingRun.doc_id == self.id))
        return [(pages, uncertain) for pages, uncertain in events], cost or Decimal(0)

    async def execute(self, statement: str) -> None:
        async with self.sf() as s:
            await s.execute(sqlalchemy.text(statement), {"doc": self.id})
            await s.commit()


@pytest.fixture
async def report(session_factory: Any, store: Any, postgres_url: str) -> Scanned:
    """`ocr` is due."""
    report = await Scanned(session_factory, store, postgres_url).create()
    await report.request("ocr")
    return report


# --- accepted ------------------------------------------------------------------------------


async def test_a_reading_is_recorded_from_sending_to_the_end(report: Scanned) -> None:
    assert await report.read() == "done"
    [operation] = await report.operations()
    [step] = await report.steps("ocr")
    assert (operation.state, operation.token, operation.pages) == ("collected", None, 3)
    assert operation.stage_run_id == step.id
    assert await report.charged() == ([(3, False)], 3)
    async with report.sf() as s:
        event = await s.get(OcrUsageEvent, operation.id)
    assert event is not None and event.azure_model == "prebuilt-layout"


async def test_a_worker_killed_after_acceptance_does_not_pay_again(report: Scanned) -> None:
    report.azure.on_collect = raising(Killed())
    await report.killed()
    [operation] = await report.operations()
    assert operation.state == "accepted" and operation.token
    assert (operation.pages, await report.charged()) == (ESTIMATE, ([], 0))

    report.azure.on_collect = nothing
    assert await report.read() == "done"
    assert report.azure.submits == 1
    assert await report.charged() == ([(3, False)], 3)


async def test_a_result_that_takes_too_long_is_collected_later(report: Scanned) -> None:
    report.azure.on_collect = raising(TimeoutError())
    assert await report.read() == "unavailable"
    assert await report.is_waiting() and await report.states() == ["accepted"]
    report.azure.on_collect = nothing
    assert await report.read() == "done"
    assert report.azure.submits == 1


async def test_the_charge_commits_with_the_end_of_the_step(
    report: Scanned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If that fails, neither is there, and whoever finds the stored result counts it."""
    async def broken(*args: object) -> tuple[str, ...]:
        raise RuntimeError("before the commit")

    with monkeypatch.context() as patch:
        patch.setattr(step_module, "settle_run", broken)
        with pytest.raises(RuntimeError):
            await report.read()
    assert await report.states() == ["accepted"] and await report.charged() == ([], 0)
    assert len(await report.stored()) == 1

    await report.lose_worker()
    assert await report.read() == "done"
    assert (report.azure.submits, report.azure.collects) == (1, 1)
    assert await report.states() == ["collected"]
    assert await report.charged() == ([(3, False)], 3)


async def test_a_step_that_stops_while_azure_reads_is_charged_once(report: Scanned) -> None:
    """Counted by the sweep, which has no settings of its own for it."""
    report.azure.on_collect = raising(Killed())
    for _ in range(3):
        assert await report.charged() == ([], 0)
        await report.killed()
    assert not await report.is_waiting() and await report.outcome() == "stopped"
    assert await report.states() == ["accepted"]
    assert await report.charged() == ([(ESTIMATE, True)], ESTIMATE)

    report.azure.on_collect = nothing
    await report.request("ocr")
    assert await report.read() == "done"
    assert report.azure.submits == 1 and await report.states() == ["collected"]
    assert await report.charged() == ([(3, False)], 3), "the run that sent it pays what it was"
    async with report.sf() as s:
        assert await RegistryRepository(s).page_count(report.id) == 3


async def test_an_old_result_is_used_and_costs_nothing(report: Scanned) -> None:
    """A Report read before operations were recorded."""
    await report.read()
    await report.execute("DELETE FROM ocr_operation WHERE doc_id = :doc")
    await report.execute("DELETE FROM ocr_usage_event WHERE doc_id = :doc")
    await report.drain()
    await report.request("ocr")
    assert await report.read() == "done"
    assert report.azure.submits == 1
    assert await report.states() == [] and await report.charged() == ([], 3)


# --- uncertain -----------------------------------------------------------------------------


async def test_a_worker_killed_while_sending_is_charged_and_repeated_once(
    report: Scanned,
) -> None:
    report.azure.on_submit = raising(Killed())
    await report.killed()
    assert await report.states() == ["submitting"]
    report.azure.on_submit = nothing
    assert await report.read() == "done"
    assert await report.states() == ["uncertain", "collected"] and report.azure.submits == 2
    assert await report.charged() == ([(ESTIMATE, True), (3, False)], ESTIMATE + 3)
    async with report.sf() as s:
        assert await RegistryRepository(s).page_count(report.id) == 3, "not the estimate"


async def lose_two_replies(report: Scanned) -> None:
    report.azure.on_submit = raising(OcrUncertain("no reply"))
    assert await report.read() == "uncertain_charge"
    assert await report.is_waiting()
    assert await report.read() == "uncertain_charge"
    report.azure.on_submit = nothing


async def test_a_second_uncertain_charge_stops_the_step(report: Scanned) -> None:
    await lose_two_replies(report)
    assert not await report.is_waiting() and report.azure.submits == 2
    assert await report.outcome() == "stopped"
    assert (await report.run()).gaps == {
        "ocr": {"stopped": "uncertain_charge"}, "after": {"not_made": True}}
    assert await report.charged() == ([(ESTIMATE, True)] * 2, 2 * ESTIMATE)


async def test_only_a_retry_of_ocr_itself_allows_more(report: Scanned) -> None:
    await lose_two_replies(report)
    await report.request("ocr")
    assert await report.read() == "uncertain_charge"
    await report.retry("after")  # nobody agreed to pay for OCR
    await report.request("ocr")
    assert await report.read() == "uncertain_charge"
    assert not await report.is_waiting() and report.azure.submits == 2

    await report.retry("ocr")
    assert await report.read() == "done" and report.azure.submits == 3


async def test_a_retry_that_joins_an_open_retry_allows_more_too(report: Scanned) -> None:
    await lose_two_replies(report)
    await report.retry("ocr")
    report.azure.on_submit = raising(OcrUncertain("no reply"))
    assert await report.read() == "uncertain_charge"
    run = await report.run()
    await report.retry("ocr")
    assert (await report.run()).id == run.id
    assert await report.read() == "uncertain_charge"
    assert await report.is_waiting(), "the first loss of this run does not count any more"


async def test_a_step_stopped_by_a_long_outage_is_charged_for_what_azure_still_has(
    report: Scanned,
) -> None:
    report.azure.on_collect = raising(http(503))
    assert await report.read() == "unavailable"
    async with report.sf() as s:
        await s.execute(sqlalchemy.update(ServiceHealth).values(
            state="open", cooldown_seconds=600, retry_at=ago(-600),
            unavailable_since=ago(90_000)))
        await s.commit()
    await report.set_step("ocr", available_at=ago(90_000), owed_since=ago(90_000))
    assert await stop_waiting_steps(report.sf, report.resolver, BreakerRules()) == 1
    assert await report.outcome() == "stopped" and await report.states() == ["accepted"]
    assert await report.charged() == ([(ESTIMATE, True)], ESTIMATE)


@pytest.mark.parametrize(("age", "submits"), [
    (timedelta(hours=23), 1), (timedelta(hours=25), 2)])
async def test_a_result_is_asked_for_until_a_day_after_sending(
    report: Scanned, age: timedelta, submits: int
) -> None:
    report.azure.on_collect = raising(Killed())
    await report.killed()
    await report.execute("UPDATE ocr_operation SET submitted_at = submitted_at - interval "
                         f"'{int(age.total_seconds())} seconds' WHERE doc_id = :doc")
    report.azure.on_collect = nothing
    assert await report.read() == "done"
    assert report.azure.submits == submits
    assert await report.states() == ["expired", "collected"][-submits:]


# --- the lease and the database ------------------------------------------------------------


async def test_a_worker_that_lost_its_lease_while_sending_writes_nothing(
    report: Scanned,
) -> None:
    loop = asyncio.get_running_loop()
    report.azure.on_submit = lambda: asyncio.run_coroutine_threadsafe(
        report.execute("UPDATE stage_run SET lease_token = 'another worker' "
                       "WHERE doc_id = :doc AND stage_name = 'ocr'"), loop).result(30)
    assert await report.read() == "running"
    [operation] = await report.operations()
    assert (operation.state, operation.token) == ("submitting", None)
    assert report.azure.collects == 0 and await report.charged() == ([], 0)


async def test_the_token_is_saved_after_a_short_outage(
    report: Scanned, postgres_url: str
) -> None:
    with proxied(postgres_url) as (proxy, url, proxy_loop):
        async def up_again() -> None:
            await asyncio.sleep(4)
            await proxy.up()

        def cut() -> None:
            proxy.down_from_thread()
            asyncio.run_coroutine_threadsafe(up_again(), proxy_loop)

        report.azure.on_submit = cut
        assert await report.read(database_url=url, lease_seconds=40) == "done"
    assert report.azure.submits == 1 and await report.states() == ["collected"]


async def test_a_report_has_one_open_operation(report: Scanned) -> None:
    """What keeps two attempts from both sending, should all else fail."""
    step = (await report.steps("ocr"))[-1]

    def sent(state: str) -> OcrOperation:
        return OcrOperation(id=str(uuid.uuid4()), doc_id=report.id, stage_run_id=step.id,
                            state=state, page_price_inr=Decimal(1), azure_model="m")

    async with report.sf() as s:
        s.add_all([sent("uncertain"), sent("collected"), sent("accepted")])
        await s.commit()
    async with report.sf() as s:
        s.add(sent("submitting"))
        with pytest.raises(sqlalchemy.exc.IntegrityError, match="uq_ocr_operation_open"):
            await s.commit()


async def test_operations_go_with_their_report_and_the_cost_stays(report: Scanned) -> None:
    await report.read()
    run = await report.run()
    async with report.sf() as s:
        await DocumentRepository(s).delete(report.id)
        await s.commit()
    assert await report.operations() == []
    async with report.sf() as s:
        kept = await s.get(ProcessingRun, run.id)
        assert await s.scalar(select(func.count()).select_from(StageRun)
                              .where(StageRun.doc_id == report.id)) == 0
    assert kept is not None and kept.cost_inr == 3
