"""A PDF is never sent to OCR twice unless its first charge is uncertain, and then once
(E2 spec §6.2). Over the in-memory worker of test_run_step.py; on Postgres in
tests/integration/documents/test_ocr_operations.py."""

import copy
import traceback
from collections.abc import Callable, Mapping
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
import structlog
from azure.core.exceptions import HttpResponseError, ServiceRequestError, ServiceResponseError

from fdi.infrastructure.ocr.errors import OcrResultLost, OcrUncertain, OcrUnreadable
from fdi.modules.documents.models import OcrOperation
from fdi.modules.documents.pipeline import step as step_module
from fdi.modules.documents.pipeline.failures import BreakerRules, RetryRules, Service
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.repositories.ocr import OcrOperationRepository
from fdi.modules.documents.services import (
    ocr_operations,
    outages,
    processing,
    retries,
)
from fdi.modules.documents.services.spending import PdfCost
from fdi.modules.documents.stages.ocr import OcrStage
from tests.unit.documents.conftest import Health
from tests.unit.documents.test_run_step import Stage, Worker, worker  # noqa: F401

TOKEN = "the-secret-token"
WITHOUT_BREAKERS = RetryRules(breakers=BreakerRules(enabled=False))


class Killed(BaseException):
    """The worker is gone: no handler runs."""


def nothing() -> None: ...


class Azure:
    """An `OcrClient`. `on_submit` and `on_collect` run in each call, and may raise."""

    def __init__(self) -> None:
        self.submits = self.collects = 0
        self.on_submit: Callable[[], object] = nothing
        self.on_collect: Callable[[], object] = nothing

    def submit(self, pdf: bytes) -> str:
        self.submits += 1
        self.on_submit()
        return TOKEN

    def collect(self, token: str, *, timeout_s: float) -> Mapping[str, object]:
        assert token == TOKEN
        self.collects += 1
        self.on_collect()
        return {"content": "x", "pages": [{"pageNumber": n} for n in (1, 2, 3)]}

    def analyze(self, pdf: bytes) -> Mapping[str, object]:
        raise AssertionError("a step records what it sends")


class Ledger(OcrOperationRepository):
    """The repository, with its rows in memory. What `charge` and `end` do is real."""

    rows: list[OcrOperation]
    old = False

    def __init__(self, worker: Worker) -> None:  # noqa: F811
        self._s = worker  # type: ignore[assignment]

    async def open(self, doc_id: str) -> OcrOperation | None:
        return next((o for o in self.rows if o.state in ("submitting", "accepted")), None)

    async def too_old(self, operation: OcrOperation) -> bool:
        return self.old

    async def begin(self, operation_id: str, **values: Any) -> None:
        if all(o.id != operation_id for o in self.rows):
            now = self._s.now()  # type: ignore[attr-defined]
            self.rows.append(OcrOperation(
                id=operation_id, state="submitting", submitted_at=now, updated_at=now, **values))

    async def discard(self, operation_id: str) -> None:
        self.rows[:] = [o for o in self.rows if o.id != operation_id]

    async def lost_count(self, doc_id: str) -> int:
        return sum(o.state in ("uncertain", "expired") and not o.repeat_allowed
                   for o in self.rows)

    async def allow_repeat(self, doc_id: str) -> None:
        for o in self.rows:
            o.repeat_allowed = True

    async def _update(self, operation_id: str, **values: object) -> None:
        for o in self.rows:
            if o.id == operation_id:
                for name, value in values.items():
                    setattr(o, name, value)


class Reading:
    """One Report whose `ocr` is the real stage."""

    def __init__(self, worker: Worker, health: Health) -> None:  # noqa: F811
        self.worker, self.health, self.azure = worker, health, Azure()
        self.charges: dict[str, tuple[int, bool]] = {}
        self.rules = RetryRules()
        worker.registry = StageRegistry()
        for stage in (OcrStage(), Stage("after", "ocr")):
            worker.registry.register(stage)
        worker.resolver = DagResolver(worker.registry.all())

    @property
    def rows(self) -> list[OcrOperation]:
        return Ledger.rows

    async def read(self, *, ahead: bool = False) -> str:
        """Deliver `ocr`, due or waiting; how this attempt ended. `ahead`: as the step that
        tries Azure, when it is time for that."""
        w = self.worker
        step_id = w.id_of("ocr")
        if ahead and self.health.state(Service.AZURE_OCR) == "open":
            self.health.now += 3600
            await self.health.take_test(Service.AZURE_OCR, step_id)
        await step_module.run_step(
            step_id, session_factory=lambda: w, store=w.store,  # type: ignore[arg-type]
            registry=w.registry, resolver=w.resolver, services={"ocr": self.azure},
            database_url="", lease_seconds=120, rules=self.rules)
        step = await w.get_step(step_id)
        assert step is not None
        return step.error_kind or step.status

    def attempt(self) -> int:
        return [s.attempt for s in self.worker.steps if s.stage_name == "ocr"][-1]

    async def killed(self) -> None:
        """This attempt's worker is lost, and the next attempt is queued."""
        with pytest.raises(Killed):
            await self.read()
        await self.lost()

    async def lost(self) -> None:
        w = self.worker
        step = await w.get_step(w.id_of("ocr"))
        assert step is not None
        step.status, step.error_kind = "failed", "worker_lost"
        await w.queue_step(run_id=step.processing_run_id or "", doc_id="doc", stage="ocr",
                           attempt=step.attempt + 1)

    async def retry(self, stage: str) -> None:
        """A person presses Retry for this step."""
        w = self.worker
        await processing.request_processing(
            w, w.resolver, doc_id="doc", from_stage=stage,  # type: ignore[arg-type]
            retry_of=w.runs[-1].id)

    def states(self) -> list[str]:
        return [o.state for o in self.rows]

    def is_waiting(self) -> bool:
        return "ocr" in self.worker.queued()


@pytest.fixture
async def reading(
    worker: Worker, health: Health, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> Reading:
    reading = Reading(worker, health)
    monkeypatch.setattr(Ledger, "rows", [], raising=False)
    monkeypatch.setattr(Ledger, "old", False)
    for module in (ocr_operations, retries, processing, outages):
        monkeypatch.setattr(module, "OcrOperationRepository", Ledger)
    for name in ("RegistryRepository", "StepRepository"):
        monkeypatch.setattr(ocr_operations, name, lambda s: s)
    monkeypatch.setattr(ocr_operations, "count_pages", lambda pdf: 7)
    monkeypatch.setattr("fdi.modules.documents.repositories.ocr.StepRepository", lambda s: s)

    class Usage:
        def __init__(self, s: object) -> None: ...

        async def ocr_pages(self, id: str) -> int | None:
            return reading.charges[id][0] if id in reading.charges else None

        async def record_ocr_usage(self, id: str, *, page_count: int, uncertain: bool,
                                   **_: object) -> None:
            reading.charges[id] = (page_count, uncertain)

        async def confirm_ocr_usage(self, id: str, *, page_count: int) -> None:
            reading.charges[id] = (page_count, False)

    monkeypatch.setattr("fdi.modules.documents.repositories.ocr.UsageRepository", Usage)
    monkeypatch.setattr(worker, "flush", _flush, raising=False)

    async def get_bytes(key: str) -> bytes:
        return b"%PDF"

    monkeypatch.setattr(worker.store, "get_bytes", get_bytes, raising=False)
    monkeypatch.setattr("fdi.modules.documents.pipeline.run.RegistryRepository",
                        lambda s: SimpleNamespace(get_document=_document))

    run = worker.lease.run

    def run_with_ledger(fn: Callable[..., Any]) -> object:
        """What a transaction that fails did to these rows is undone too."""
        kept = [(o, dict(o.__dict__)) for o in Ledger.rows]
        charges = copy.copy(reading.charges)
        try:
            return run(fn)
        except Exception:
            Ledger.rows[:] = [o for o, _ in kept]
            for o, values in kept:
                for name in ("state", "token", "pages"):
                    setattr(o, name, values.get(name))
            reading.charges = charges
            raise

    monkeypatch.setattr(worker.lease, "run", run_with_ledger)
    await worker.request("ocr")
    return reading


async def _flush() -> None: ...


async def _document(doc_id: str) -> object:
    return SimpleNamespace(checksum="abc")


def raising(exc: BaseException) -> Callable[[], None]:
    def fail() -> None:
        raise exc
    return fail


def http(status: int) -> HttpResponseError:
    error = HttpResponseError("x")
    error.status_code = status
    return error


# --- what is charged ---------------------------------------------------------------------


async def test_a_reading_is_charged_with_its_pages_at_the_end(reading: Reading) -> None:
    seen: list[object] = []
    reading.azure.on_submit = lambda: seen.append((reading.states(), reading.rows[0].pages))
    reading.azure.on_collect = lambda: seen.append(
        (reading.states(), reading.rows[0].token, len(reading.charges)))
    assert await reading.read() == "done"
    assert seen == [(["submitting"], 7), (["accepted"], TOKEN, 0)]
    assert reading.states() == ["collected"] and reading.rows[0].token is None
    assert list(reading.charges.values()) == [(3, False)]
    assert reading.worker.cost == 3 and reading.worker.pages == [], "counted once"


async def test_a_stored_result_costs_nothing(reading: Reading) -> None:
    await reading.read()
    await reading.worker.request("ocr")
    assert await reading.read() == "done"
    assert reading.azure.submits == 1 and reading.worker.cost == 3


async def test_an_old_result_without_an_operation_is_used(reading: Reading) -> None:
    await reading.read()
    reading.rows.clear()
    reading.charges.clear()
    await reading.worker.request("ocr")
    assert await reading.read() == "done"
    assert reading.azure.submits == 1 and not reading.charges


async def test_a_worker_lost_after_storing_the_result_leaves_its_charge_to_the_next(
    reading: Reading, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stored() -> None:
        if reading.worker.store.objects:
            raise Killed

    monkeypatch.setattr(reading.worker.lease, "wait_until_safe", stored)
    await reading.killed()
    assert not reading.charges
    monkeypatch.setattr(reading.worker.lease, "wait_until_safe", nothing)
    assert await reading.read() == "done"
    assert (reading.azure.submits, reading.azure.collects) == (1, 1)
    assert list(reading.charges.values()) == [(3, False)], "Azure's number, not the estimate"


# --- an operation that Azure accepted -------------------------------------------------------


async def test_a_worker_lost_after_acceptance_does_not_submit_again(reading: Reading) -> None:
    reading.azure.on_collect = raising(Killed())
    await reading.killed()
    reading.azure.on_collect = nothing
    assert await reading.read() == "done"
    assert (reading.azure.submits, reading.worker.cost) == (1, 3)


@pytest.mark.parametrize(("error", "kind"), [
    (http(429), "rate_limited"), (http(503), "unavailable"), (http(401), "refused"),
    (ServiceRequestError("x"), "unavailable"), (ServiceResponseError("x"), "unavailable"),
    (TimeoutError(), "unavailable"), (ValueError("a bug"), "code_error")])
async def test_no_failure_while_waiting_leads_to_a_second_submission(
    reading: Reading, error: Exception, kind: str
) -> None:
    reading.azure.on_collect = raising(error)
    assert await reading.read() == kind
    assert reading.states() == ["accepted"]
    if not reading.is_waiting():  # refused: somebody has to ask for it again
        await reading.worker.request("ocr")
    reading.azure.on_collect = nothing
    assert await reading.read() == "done"
    assert (reading.azure.submits, reading.worker.cost) == (1, 3)


@pytest.mark.parametrize("error", [
    http(503), TimeoutError(), OcrResultLost("gone"), OcrUnreadable("x"), ValueError("a bug")])
async def test_no_error_carries_the_token_to_sentry(
    reading: Reading, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Sentry reads the local variables of each frame, and the causes."""
    sent: list[BaseException] = []
    monkeypatch.setattr(step_module, "capture_failure", sent.append)
    reading.azure.on_collect = raising(error)
    await reading.read()
    [exc] = sent
    seen: list[str] = []
    todo: list[BaseException | None] = [exc]
    while todo:
        if (exc := todo.pop()) is not None:  # type: ignore[assignment]
            seen += [repr(v) for frame, _ in traceback.walk_tb(exc.__traceback__)
                     for v in frame.f_locals.values()]
            todo += [exc.__cause__, None if exc.__suppress_context__ else exc.__context__]
    assert seen and TOKEN not in " ".join(seen)


async def test_a_step_that_stops_while_azure_reads_counts_the_charge_once(
    reading: Reading,
) -> None:
    """Its estimate, as nobody may ever ask for the result. If somebody does, it costs what
    Azure read, and no more."""
    reading.rules = WITHOUT_BREAKERS
    reading.azure.on_collect = raising(http(503))
    for _ in range(5):
        assert reading.is_waiting() and not reading.charges
        await reading.read()
    assert not reading.is_waiting()
    assert list(reading.charges.values()) == [(7, True)] and reading.worker.cost == 7
    reading.azure.on_collect = nothing
    await reading.worker.request("ocr")
    assert await reading.read() == "done"
    assert (reading.azure.submits, reading.worker.cost) == (1, 3)
    assert list(reading.charges.values()) == [(3, False)], "Azure's number"


async def test_an_outage_while_azure_reads_uses_no_attempt(reading: Reading) -> None:
    reading.azure.on_collect = raising(http(503))
    for _ in range(12):
        assert await reading.read(ahead=True) == "unavailable"
        assert reading.is_waiting()
    assert reading.attempt() == 3 and not reading.charges
    reading.azure.on_collect = nothing
    assert await reading.read(ahead=True) == "done"
    assert (reading.azure.submits, reading.worker.cost) == (1, 3)


async def test_a_step_stopped_by_a_long_outage_counts_what_azure_still_has(
    reading: Reading, health: Health, monkeypatch: pytest.MonkeyPatch
) -> None:
    reading.azure.on_collect = raising(http(503))
    await reading.read()
    w = reading.worker

    async def waited_out(step_id: str) -> list[tuple[str, str, str]]:
        return [(step_id, "doc", "away for a day")]

    async def stop_queued(step_id: str, *, kind: str, error: str) -> None:
        step = await w.get_step(step_id)
        assert step is not None
        step.status, step.error_kind = "failed", kind

    monkeypatch.setattr(health, "waited_out", waited_out, raising=False)
    monkeypatch.setattr(w, "stop_queued", stop_queued, raising=False)
    for name in ("RegistryRepository", "StepRepository"):
        monkeypatch.setattr(outages, name, lambda s: s)
    assert await outages._stop_waiting(
        w, w.resolver, w.id_of("ocr"), "doc", BreakerRules())  # type: ignore[arg-type]
    assert list(reading.charges.values()) == [(7, True)] and reading.worker.cost == 7
    monkeypatch.setattr(Ledger, "old", True)  # a day later its result is gone
    reading.azure.on_collect = nothing
    await w.request("ocr")
    assert await reading.read(ahead=True) == "done"
    assert reading.states() == ["expired", "collected"] and reading.worker.cost == 7 + 3


async def test_a_pdf_that_takes_long_is_no_outage(reading: Reading, health: Health) -> None:
    """Azure answered each time, that it was still reading."""
    health.open(Service.AZURE_OCR, test_in=0)
    await health.take_test(Service.AZURE_OCR, reading.worker.id_of("ocr"))
    reading.azure.on_collect = raising(TimeoutError())
    assert await reading.read() == "unavailable"
    assert health.state(Service.AZURE_OCR) == "closed" and reading.attempt() == 2


@pytest.mark.parametrize("gone", ["old", "deleted"])
async def test_a_result_that_is_gone_is_an_uncertain_charge(
    reading: Reading, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    reading.azure.on_collect = raising(Killed())
    await reading.killed()
    if gone == "old":
        monkeypatch.setattr(Ledger, "old", True)
        reading.azure.on_collect = nothing
    else:
        reading.azure.on_collect = raising(OcrResultLost("gone"))
        assert await reading.read() == "uncertain_charge"
        reading.azure.on_collect = nothing
    assert await reading.read() == "done"
    assert reading.states() == ["expired", "collected"] and reading.azure.submits == 2
    assert list(reading.charges.values()) == [(7, True), (3, False)]


async def test_a_pdf_that_azure_could_not_read_costs_nothing(reading: Reading) -> None:
    reading.azure.on_collect = raising(OcrUnreadable("InvalidContent"))
    assert await reading.read() == "refused"
    assert reading.states() == [] and not reading.charges and not reading.is_waiting()


# --- a submission that is uncertain ---------------------------------------------------------


async def test_a_worker_lost_while_sending_is_charged_and_repeated_once(
    reading: Reading,
) -> None:
    reading.azure.on_submit = raising(Killed())
    await reading.killed()
    assert reading.states() == ["submitting"]
    reading.azure.on_submit = nothing
    assert await reading.read() == "done"
    assert reading.states() == ["uncertain", "collected"] and reading.azure.submits == 2
    assert list(reading.charges.values()) == [(7, True), (3, False)]
    assert reading.worker.cost == 10


async def test_a_second_uncertain_charge_stops_the_step(reading: Reading) -> None:
    reading.azure.on_submit = raising(OcrUncertain("no reply"))
    assert await reading.read() == "uncertain_charge"
    assert reading.is_waiting()
    assert await reading.read() == "uncertain_charge"
    assert not reading.is_waiting()
    assert reading.azure.submits == 2 and reading.worker.cost == 14


async def test_an_uncertain_charge_of_an_outage_counts_for_the_breaker_and_for_the_report(
    reading: Reading, health: Health
) -> None:
    """Other Reports wait now. This one has used one of its two, outage or not."""
    for _ in range(2):  # two other Reports
        await health.failed(Service.AZURE_OCR, retry_after=None, error="x")
    reading.azure.on_submit = raising(OcrUncertain("504", azure_away=True))
    assert await reading.read() == "uncertain_charge"
    assert health.state(Service.AZURE_OCR) == "open"
    assert reading.is_waiting() and reading.attempt() == 2
    assert await reading.read() == "queued", "held back"
    assert reading.azure.submits == 1
    assert await reading.read(ahead=True) == "uncertain_charge"
    assert not reading.is_waiting() and reading.azure.submits == 2


@pytest.mark.parametrize(("azure_away", "shortest", "longest"), [
    (True, 900, 900), (False, 15, 30)])
async def test_the_one_repeat_waits_until_a_short_outage_is_over(
    reading: Reading, monkeypatch: pytest.MonkeyPatch, azure_away: bool, shortest: float,
    longest: float,
) -> None:
    waits: list[float] = []
    queue = reading.worker.queue_step

    async def queue_step(**values: Any) -> str:
        if values["stage"] == "ocr":
            waits.append(values.get("delay_seconds", 0))
        return await queue(**values)

    monkeypatch.setattr(reading.worker, "queue_step", queue_step)
    reading.azure.on_submit = raising(OcrUncertain("x", azure_away=azure_away))
    await reading.read()
    [wait] = waits
    assert shortest <= wait <= longest


async def test_other_uncertain_charges_say_nothing_about_azure(
    reading: Reading, health: Health
) -> None:
    reading.azure.on_submit = raising(OcrUncertain("202 without an operation"))
    await reading.read()
    await reading.read()
    await reading.worker.request("ocr")
    assert await reading.read() == "uncertain_charge", "without sending it"
    assert health.rows.get(Service.AZURE_OCR) is None


async def test_lost_workers_and_lost_replies_count_together(reading: Reading) -> None:
    """The rule is for the Report: each kind of failure alone would allow more."""
    reading.azure.on_submit = raising(Killed())
    await reading.killed()
    reading.azure.on_submit = raising(OcrUncertain("no reply"))
    assert await reading.read() == "uncertain_charge"
    assert not reading.is_waiting() and reading.azure.submits == 2


async def test_two_lost_workers_are_the_end_too(reading: Reading) -> None:
    reading.azure.on_submit = raising(Killed())
    await reading.killed()
    await reading.killed()
    assert await reading.read() == "uncertain_charge"
    assert not reading.is_waiting()
    assert reading.azure.submits == 2 and reading.states() == ["uncertain"] * 2


async def test_only_a_retry_of_ocr_itself_lifts_the_limit(reading: Reading) -> None:
    reading.azure.on_submit = raising(OcrUncertain("no reply"))
    await reading.read()
    await reading.read()
    reading.azure.on_submit = nothing
    await reading.worker.request("ocr")
    assert await reading.read() == "uncertain_charge" and reading.azure.submits == 2
    await reading.retry("after")  # nobody agreed to pay for OCR
    await reading.worker.request("ocr")
    assert await reading.read() == "uncertain_charge" and reading.azure.submits == 2
    await reading.retry("ocr")
    assert await reading.read() == "done" and reading.azure.submits == 3


async def test_a_retry_that_joins_an_open_retry_lifts_the_limit_again(
    reading: Reading,
) -> None:
    reading.azure.on_submit = raising(OcrUncertain("no reply"))
    await reading.read()
    await reading.read()
    await reading.retry("ocr")
    runs = len(reading.worker.runs)
    await reading.read()
    await reading.retry("ocr")  # while its one repeat waits
    assert len(reading.worker.runs) == runs
    assert await reading.read() == "uncertain_charge"
    assert reading.is_waiting(), "one more, as the person asked"
    reading.azure.on_submit = nothing
    assert await reading.read() == "done" and reading.azure.submits == 5


@pytest.mark.parametrize(("error", "kind"), [
    (http(429), "rate_limited"), (http(503), "unavailable"), (http(400), "refused"),
    (ServiceRequestError("x"), "unavailable")])
async def test_what_azure_did_not_accept_costs_nothing(
    reading: Reading, error: Exception, kind: str
) -> None:
    reading.azure.on_submit = raising(error)
    assert await reading.read() == kind
    assert reading.states() == [] and not reading.charges


# --- the lease and the database -------------------------------------------------------------


async def test_nothing_is_sent_once_the_lease_is_not_safe(
    reading: Reading, monkeypatch: pytest.MonkeyPatch
) -> None:
    def too_late(pdf: bytes) -> int:
        reading.worker.lease.is_safe = False
        return 7

    monkeypatch.setattr(ocr_operations, "count_pages", too_late)
    assert await reading.read() == "running"
    assert reading.azure.submits == 0 and reading.states() == []


async def test_a_worker_that_lost_its_lease_while_sending_writes_nothing(
    reading: Reading,
) -> None:
    def taken() -> None:
        for step in reading.worker.steps:
            step.lease_token = "another worker"

    reading.azure.on_submit = taken
    assert await reading.read() == "running"
    assert reading.states() == ["submitting"] and reading.rows[0].token is None
    assert reading.azure.collects == 0 and not reading.charges


async def test_the_token_is_saved_after_a_short_outage(reading: Reading) -> None:
    reading.azure.on_submit = lambda: reading.worker.lease.failures.extend(
        [ConnectionError(), ConnectionError()])
    assert await reading.read() == "done"
    assert reading.azure.submits == 1 and reading.states() == ["collected"]


async def test_a_token_that_cannot_be_saved_is_an_uncertain_charge(reading: Reading) -> None:
    def away() -> None:
        reading.worker.lease.is_safe = False
        # The first try, and the last one after the lease has run out.
        reading.worker.lease.failures.extend([ConnectionError(), ConnectionError()])

    reading.azure.on_submit = away
    with structlog.testing.capture_logs() as logs:
        await reading.read()
    assert "ocr.token_not_saved" in [line["event"] for line in logs]
    assert TOKEN not in str(logs)
    assert reading.states() == ["submitting"]


# --- a paused Batch ------------------------------------------------------------------------


@pytest.mark.parametrize("why", ["paused", "spending_limit"])
@pytest.mark.parametrize("accepted", [False, True])
async def test_no_pdf_is_sent_once_the_batch_may_not_go_on(
    reading: Reading, monkeypatch: pytest.MonkeyPatch, accepted: bool, why: str
) -> None:
    """Also if the pause comes after the claim, or Azure has just deleted the result the
    step was let through for."""
    class Batches:
        def __init__(self, s: object) -> None: ...

        async def holds(self, step_id: str) -> bool:
            return False

    async def why_stop(s: object, step_id: str, *, pdf: PdfCost) -> str | None:
        assert pdf == PdfCost(7, Decimal(7))
        assert reading.states()[-1] == "submitting", "it is on record first"
        return paused

    paused: str | None = None
    monkeypatch.setattr(step_module, "BatchRepository", Batches)
    monkeypatch.setattr(ocr_operations, "why_stop", why_stop)
    reading.worker.runs[-1].batch_id = "batch"
    if accepted:
        reading.azure.on_collect = raising(Killed())
        await reading.killed()
        monkeypatch.setattr(Ledger, "old", True)
    submits, paused = reading.azure.submits, why
    await reading.read()
    assert reading.is_waiting() and reading.azure.submits == submits
    assert reading.states() == (["expired"] if accepted else [])
    assert reading.attempt() == (2 if accepted else 1)

    marked = why if why == "spending_limit" else None
    step = reading.worker.steps[-1]
    assert step.error_kind == marked
    assert step.gaps == ({"needs_inr": "7"} if marked else None)

    paused, reading.azure.on_collect = None, nothing
    assert await reading.read() == "done" and reading.azure.submits == submits + 1
