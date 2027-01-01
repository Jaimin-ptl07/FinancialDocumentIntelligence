"""The list of stopped steps and the Retry of many Reports, over their real SQL on SQLite.
Locks and the routes are for tests/integration/documents/test_stopped_steps_api.py."""

from base64 import urlsafe_b64decode
from datetime import UTC, datetime, timedelta
from time import perf_counter
from types import SimpleNamespace
from typing import Any

import pytest

from fdi.modules.companies.models import Company
from fdi.modules.documents import stopped_router
from fdi.modules.documents.models import ProcessingBatch
from fdi.modules.documents.repositories.queue import QueueRepository
from fdi.modules.documents.repositories.stopped import UNRECORDED, StoppedRepository
from fdi.modules.documents.services import stopped_steps as service
from fdi.modules.documents.services.outside import StepKeys
from fdi.modules.documents.services.processing import request_processing
from fdi.modules.documents.services.report_retry import NothingToRetry, Retry
from fdi.modules.documents.services.report_statuses import ReportStatuses
from fdi.modules.documents.services.retry_cost import RetryCost
from fdi.modules.documents.services.stopped_steps import (
    Budget,
    Chosen,
    choose_reports,
    cost_of,
    retry_reports,
    stopped_steps,
)
from fdi.modules.documents.services.technical_text import LONGEST_ERROR, shown_error
from fdi.modules.documents.stopped_schemas import RetryStoppedIn, StoppedStepsOut
from fdi.modules.usage.models import LlmUsageEvent
from tests.unit.documents.report_rows import PLAN, RESOLVER
from tests.unit.documents.test_status_repository import (
    FAILED,
    T0,
    Database,
    db,  # noqa: F401 -- a fixture
    no_clock,  # noqa: F401 -- a fixture
    queued,
    statuses,
    with_gaps,
)

pytestmark = pytest.mark.usefixtures("no_clock")

OPEN = {"finished_at": None, "outcome": None}


async def listed(db: Database, **how: Any) -> StoppedStepsOut:  # noqa: F811
    return await stopped_steps(
        db, **{"kind": None, "after": None, "limit": 50} | how)  # type: ignore[arg-type]


def stopped_report(db: Database, doc_id: str, at: int = 60, *, stage: str = "quality",  # noqa: F811
                   **how: object) -> None:
    """Processed, but for one step that stopped."""
    db.report(doc_id, link_status="linked")
    db.run(doc_id, f"run-{doc_id}")
    db.read(doc_id, f"run-{doc_id}")
    db.step(doc_id, stage, run=f"run-{doc_id}", at=at, **FAILED | how)


async def test_it_lists_the_latest_attempt_of_what_has_not_succeeded_since(
    db: Database,  # noqa: F811
) -> None:
    db.add(Company(id="acme", cin="L1", name="Acme"))
    db.sync.flush()
    db.report("a", company_id="acme", fiscal_year="FY2024-25")
    db.run("a", "first")
    db.step("a", "semantic", run="first", at=1, **FAILED)
    db.step("a", "semantic", run="first", at=2, attempt=2, **FAILED)
    db.step("a", "chunks", run="first", at=3, **FAILED)
    db.run("a", "second", at=10)
    db.step("a", "chunks", "done", 11, run="second")
    db.step("a", "quality", run="second", at=12, **FAILED | {"error_kind": "outdated_input"})

    (step,) = (await listed(db)).steps

    assert (step.id, step.attempts, step.company) == ("a-semantic-2", 2, "Acme")
    assert (step.title, step.fiscal_year) == ("Reading sections", "FY2024-25")
    assert step.error == "psycopg: boom" and "boom" not in step.problem


async def test_a_step_that_is_tried_again_has_not_stopped(db: Database) -> None:  # noqa: F811
    db.report("a")
    db.run("a", "first", **OPEN)
    db.step("a", "ocr", run="first", at=1, **FAILED)
    db.step("a", "ocr", "queued", 2, run="first")
    assert (await listed(db)).steps == []


async def test_a_step_that_waits_for_its_batch_to_get_more_money_has_not_stopped(
    db: Database,  # noqa: F811
) -> None:
    """It is queued, and its kind says why (#228)."""
    db.batch("b", "running")
    db.report("a")
    db.run("a", "first", batch_id="b", **OPEN)
    at = int((datetime.now(UTC) - T0).total_seconds() // 60)
    db.step("a", "semantic", run="first", at=at - 1, **FAILED)
    db.step("a", "semantic", "queued", at, run="first", error_kind="spending_limit")
    found = await listed(db)
    assert (found.steps, found.kinds) == ([], [])
    assert await StoppedRepository(db).lately(24) is None  # type: ignore[arg-type]
    (step,) = await QueueRepository(db).open_steps()  # type: ignore[arg-type]
    assert not step.failed_to_start


@pytest.mark.parametrize("tried", [False, True])
async def test_who_waits_for_the_limit_does_not_stand_still(
    db: Database, tried: bool  # noqa: F811
) -> None:
    """Nor wait for Azure, also before the step was tried. A free step of the Batch is due."""
    db.batch("b", "paused")
    batch = await db.get(ProcessingBatch, "b")
    batch.pause_reason = "spending_limit"
    for doc_id, stage in (("pays", "semantic"), ("free", "quality")):
        db.report(doc_id)
        db.run(doc_id, f"run-{doc_id}", batch_id="b", **OPEN)
        db.step(doc_id, stage, "queued", 0, run=f"run-{doc_id}",
                error_kind="spending_limit" if tried and doc_id == "pays" else None)

    async def due() -> list[str]:
        return [s.doc_id for s in await QueueRepository(db).open_steps()]  # type: ignore

    assert await due() == ["free"]
    batch.status, batch.pause_reason = "running", None
    db.sync.flush()
    assert sorted(await due()) == ["free", "pays"]


async def test_a_bulk_retry_leaves_a_report_to_its_batch_at_the_limit(
    db: Database,  # noqa: F811
) -> None:
    db.batch("b", "paused")
    (await db.get(ProcessingBatch, "b")).pause_reason = "spending_limit"
    stopped_report(db, "a")
    db.run("a", "again", at=90, batch_id="b", batch_doc_id="a", **OPEN)
    db.step("a", "semantic", "queued", 91, run="again", error_kind="spending_limit")
    done = service.Retried()
    await retry_reports(
        db, RESOLVER, statuses(), done, chosen=Chosen({"a": "a-quality-60"}),  # type: ignore
        budget=Budget(1e6, 9), user_id="admin", correlation_id="")
    assert [r.outcome for r in done.reports] == ["in_batch"] and done.asked == 0


async def test_a_failure_from_before_kinds_is_listed_as_it_is(db: Database) -> None:  # noqa: F811
    db.report("old")
    db.step("old", "chunks", "failed", 1, run=None, error="KeyError('semantic')")
    found = await listed(db)
    assert [(s.kind, s.error) for s in found.steps] == [(UNRECORDED, "KeyError('semantic')")]
    assert [(k.kind, k.label, k.steps) for k in found.kinds] == [
        (UNRECORDED, "From before reasons were recorded", 1)]
    assert (await listed(db, kind=UNRECORDED)).steps == found.steps
    assert (await listed(db, kind="timed_out")).steps == []


async def test_a_step_that_an_open_retry_still_has_to_make_is_not_listed(
    db: Database,  # noqa: F811
) -> None:
    """It waits for the steps before it. One that the open run does not cover has stopped."""
    stopped_report(db, "a", stage="index")
    db.step("a", "provenance", run="run-a", at=61, **FAILED)
    db.run("a", "again", at=70, retry_of="run-a", requested_steps=["index"],
           **OPEN | {"plan": ["chunks", "index"]})
    assert [(s.step, s.being_processed) for s in (await listed(db)).steps] == [
        ("provenance", False)]


async def test_it_says_when_a_report_cannot_be_retried_yet(db: Database) -> None:  # noqa: F811
    db.report("a")
    db.run("a", "first", **OPEN | {"plan": ["ocr", "quality"]})
    db.step("a", "quality", run="first", at=1, **FAILED)
    db.step("a", "ocr", "running", 2, run="first")
    (step,) = (await listed(db)).steps
    assert step.being_processed


async def test_pages_follow_each_other_without_gaps(db: Database) -> None:  # noqa: F811
    for n, doc_id in enumerate("abcde"):
        stopped_report(db, doc_id, at=60 + n // 2)  # two at a time
    seen: list[str] = []
    after = None
    while True:
        page = await listed(db, limit=2, after=after)
        seen += [step.doc_id for step in page.steps]
        assert page.kinds[0].steps == 5, "the counts are over everything"
        if page.next_cursor is None:
            break
        token = page.next_cursor + "=" * (-len(page.next_cursor) % 4)
        at, step_id = urlsafe_b64decode(token).decode().split("|")
        after = (datetime.fromisoformat(at), step_id)  # SQLite has no time zones
    assert seen == ["e", "d", "c", "b", "a"]


def test_an_error_is_shown_without_keys_and_not_at_full_length() -> None:
    shown, cut = shown_error(
        "GET https://bob:pw1@host/x?sig=abc&se=2 api-key: k3y Authorization=Bearer tok3n "
        "{'password': 'pw2'} FDI_S3_SECRET_KEY=s3c " + "x" * LONGEST_ERROR)
    assert shown is not None and cut and len(shown) == LONGEST_ERROR
    assert not [secret for secret in ("pw1", "abc", "k3y", "tok3n", "pw2", "s3c")
                if secret in shown]
    assert "https://" in shown and "host/x" in shown
    assert shown_error("KeyError('semantic')") == ("KeyError('semantic')", False)
    assert shown_error(None) == (None, False)


@pytest.mark.parametrize(("text", "secret"), [
    ("401 for Bearer eyJhbGciOi.eyJzdWIi.c2ln", "eyJ"),
    ("DefaultEndpointsProtocol=https;AccountKey=Zm9vYmFy+/8=;EndpointSuffix=x", "Zm9v"),
    ("Incorrect API key provided: sk-proj-abc123. You can find", "abc123"),
    ("openai: sk-proj-abc123def", "abc123"),
    ("postgresql://fdi:p@ss/w0rd@db:5432/fdi failed", "w0rd"),
    ("postgresql://fdi:p@ss/w0rd?x@db:5432/fdi failed", "w0rd"),
    ("login with password='my s3cret phrase' failed", "phrase"),
    ('{"password": "my s3cret phrase"}', "phrase"),
    ('{\\"password\\": \\"my s3cret phrase\\"}', "phrase"),
    ("password=ab,s3cret", "s3cret"),
    ("Server=db;Uid=fdi;Pwd=s3cret;", "s3cret"),
    ("Cookie: theme=dark; session=s3cret", "s3cret"),
    ("{'Set-Cookie': 'a=b; session=s3cret'}", "s3cret"),
])
def test_no_secret_is_shown(text: str, secret: str) -> None:
    shown, _ = shown_error(text)
    assert shown is not None and secret not in shown


@pytest.mark.parametrize("text", [
    "Basic EPS of the bearer: maximum token count 8192", "KeyError('semantic')",
    "NoSuchKey: documents/abc.pdf at http://minio:9000/bucket/documents/abc.pdf",
    "connection to db:5432 refused"])
def test_what_is_no_secret_is_shown(text: str) -> None:
    assert shown_error(text) == (text, False)


@pytest.mark.parametrize("text", [
    "a-", "a", "://", "://a@", "token", "token ", "token='", "cookie", "cookie:", "api key ",
    "bearer ", "ey-", "sk-", " ", "'", "password=\\", "a://b?"])
def test_an_error_that_quotes_anything_is_read_at_once(text: str) -> None:
    """It is done on the event loop, for up to 100 errors."""
    began = perf_counter()
    shown_error(text * (4000 // len(text)))
    assert perf_counter() - began < 0.1


# --- the Retry ----------------------------------------------------------------


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(service, "record_audit", lambda s, **row: rows.append(row))
    return rows


async def press(db: Database, chosen: Chosen, *, inr: float = 0.0,  # noqa: F811
                unknown: int = 0, step_keys: StepKeys | None = None) -> service.Retried:
    db.sync.commit()
    done = service.Retried()
    await retry_reports(
        db, RESOLVER, statuses(step_keys), done, chosen=chosen,  # type: ignore[arg-type]
        budget=Budget(inr, unknown), user_id="ana", correlation_id="c")
    return done


def reports(*doc_ids: str, gone: int = 0) -> Chosen:
    return Chosen({doc_id: f"step-of-{doc_id}" for doc_id in doc_ids}, gone=gone)


async def test_every_report_is_retried_once_and_recorded(
    db: Database, audited: list[dict[str, Any]]  # noqa: F811
) -> None:
    for doc_id in "ab":
        stopped_report(db, doc_id)
    db.step("a", "graph_load", run="run-a", at=61, **FAILED)
    chosen = await choose_reports(db, step_ids=None, kind="timed_out")  # type: ignore[arg-type]
    assert sorted(chosen.doc_ids) == ["a", "b"]

    done = await press(db, chosen)

    assert [r.outcome for r in done.reports] == ["started", "started"] and done.asked == 2
    assert await queued(db, "a") == ["graph_load", "quality"]
    assert await queued(db, "b") == ["quality"]
    assert sorted(row["subject_id"] for row in audited) == ["a", "b"]
    assert all(row["details"]["retried_together"] == 2 for row in audited)
    again = await press(db, chosen)
    assert [r.outcome for r in again.reports] == ["joined", "joined"]
    assert again.asked == 0 and len(audited) == 2


async def test_one_that_cannot_be_retried_leaves_the_others(
    db: Database, audited: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    for doc_id in ("broken", "fine"):
        stopped_report(db, doc_id)
    db.report("done")
    db.run("done", "run-done")
    db.read("done", "run-done")
    db.report("busy")
    db.run("busy", "run-busy", **OPEN)
    db.step("busy", "ocr", "queued", 1, run="run-busy")
    for doc_id, status in (("held", "paused"), ("shared", "running")):
        db.batch(status, status)
        db.report(doc_id)
        db.run(doc_id, f"run-{doc_id}", batch_id=status, **OPEN)
        db.step(doc_id, "ocr", "queued", 1, run=f"run-{doc_id}")

    async def request(s: object, resolver: object, *, doc_id: str, **how: Any) -> Any:
        if doc_id == "broken":
            raise RuntimeError("secret text of the Report")
        return await request_processing(s, resolver, doc_id=doc_id, **how)  # type: ignore[arg-type]

    monkeypatch.setattr(
        "fdi.modules.documents.services.report_retry.request_processing", request)
    done = await press(db, reports(
        "broken", "done", "busy", "held", "shared", "deleted", "fine", gone=1))

    assert [(r.doc_id, r.outcome) for r in done.reports] == [
        (None, "gone"), ("broken", "failed"), ("done", "nothing_to_retry"),
        ("busy", "being_processed"), ("held", "in_batch"), ("shared", "in_batch"),
        ("deleted", "gone"), ("fine", "started")]
    assert [row["subject_id"] for row in audited] == ["fine"]
    assert await queued(db, "broken") == []


async def test_no_more_is_started_than_was_accepted(
    db: Database, audited: list[dict[str, Any]]  # noqa: F811
) -> None:
    for doc_id in "abc":
        with_gaps(db, doc_id)
    chosen = reports("a", "b", "c")
    shown = await cost_of(db, statuses(), chosen)  # type: ignore[arg-type]
    assert (shown.reports, shown.unknown_cost, shown.not_now) == (3, 0, 0)
    assert shown.cost_inr > 0

    nothing = await press(db, chosen, unknown=3)
    assert [r.outcome for r in nothing.reports] == ["cost_not_accepted"] * 3
    assert nothing.reports[0].cost_inr == pytest.approx(shown.cost_inr / 3)
    two = await press(db, chosen, inr=round(shown.cost_inr * 2 / 3, 2))
    assert [r.outcome for r in two.reports] == ["started", "started", "cost_not_accepted"]


async def test_an_unknown_cost_is_accepted_for_as_many_as_were_shown(
    db: Database, audited: list[dict[str, Any]]  # noqa: F811
) -> None:
    """Nothing was ever paid for that tells what the steps after `ocr` will cost."""
    for doc_id in "ab":
        db.report(doc_id)
        db.run(doc_id, f"run-{doc_id}")
        db.step(doc_id, "ocr", run=f"run-{doc_id}", at=1, **FAILED)
    chosen = reports("a", "b")
    shown = await cost_of(db, statuses(), chosen)  # type: ignore[arg-type]
    assert (shown.reports, shown.unknown_cost, shown.cost_inr) == (2, 2, 0)
    done = await press(db, chosen, inr=10_000, unknown=1)
    assert [r.outcome for r in done.reports] == ["started", "cost_not_accepted"]


def test_the_budget_is_for_all_of_them_together() -> None:
    budget = Budget(inr=10.0, unknown=1)

    def asked(cost: RetryCost) -> Retry:
        return Retry("run", True, ("ocr",), cost, outside=None)  # type: ignore[arg-type]

    def takes(inr: float | None) -> bool:
        cost = RetryCost(inr, None, frozenset({"ocr"}))
        if not budget.accepted().covers(cost):
            return False
        budget.spend(asked(cost))
        return True

    assert takes(6.0) and not takes(4.5) and takes(4.0)
    assert takes(None) and not takes(None), "an unknown cost is accepted once"
    assert takes(0.0), "what is free needs no acceptance"
    cents = Budget(inr=0.0, unknown=0)
    started = 0
    while cents.accepted().covers(RetryCost(0.01, None)) and started < 5:
        cents.spend(asked(RetryCost(0.01, None)))
        started += 1
    assert started == 1, "rounding is forgiven once, and not for every Report"
    assert cents.accepted().covers(RetryCost(0.0, None))


async def test_steps_that_are_gone_are_counted(db: Database) -> None:  # noqa: F811
    stopped_report(db, "a")
    chosen = await choose_reports(
        db, step_ids=["a-quality-60", "gone", "a-quality-60"], kind=None)  # type: ignore[arg-type]
    assert chosen == Chosen({"a": "a-quality-60"}, gone=1)


async def test_only_what_stopped_lately_is_news(db: Database) -> None:  # noqa: F811
    stopped_report(db, "old")
    repository = StoppedRepository(db)  # type: ignore[arg-type]
    now = datetime.now(UTC)
    assert await repository.lately(0.001) is None
    minutes = int((now - timedelta(minutes=5) - datetime(2027, 1, 1, tzinfo=UTC)).total_seconds()
                  // 60)
    stopped_report(db, "new", at=minutes)
    found = await repository.lately(24)
    assert found is not None and found.by_kind["timed_out"] >= 1
    assert found.newest.replace(tzinfo=UTC) > now - timedelta(minutes=10)


async def test_a_step_that_stopped_during_a_retry_is_added_to_it(
    db: Database, audited: list[dict[str, Any]]  # noqa: F811
) -> None:
    stopped_report(db, "a")
    chosen = reports("a")
    await press(db, chosen)
    db.step("a", "graph_load", run="run-a", at=61, **FAILED)
    done = await press(db, chosen)
    assert [r.outcome for r in done.reports] == ["added"] and done.asked == 1
    assert await queued(db, "a") == ["graph_load", "quality"]


async def test_the_cost_names_the_step_of_each_report_that_it_counts(
    db: Database,  # noqa: F811
) -> None:
    """These are what the page sends: a Report whose step stops later was shown to nobody."""
    stopped_report(db, "a")
    db.step("a", "graph_load", run="run-a", at=61, **FAILED)
    stopped_report(db, "busy")
    db.run("busy", "again", at=70, **OPEN | {"plan": ["ocr"]})
    chosen = await choose_reports(db, step_ids=None, kind="timed_out")  # type: ignore[arg-type]
    shown = await cost_of(db, statuses(), chosen)  # type: ignore[arg-type]
    assert shown.reports == len(shown.step_ids) == 1 and shown.not_now == 1
    stopped_report(db, "later")
    again = await choose_reports(db, step_ids=shown.step_ids, kind=None)  # type: ignore[arg-type]
    assert again.doc_ids == ["a"]


async def test_a_report_that_cannot_be_looked_at_costs_the_others_nothing(
    db: Database, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    for doc_id in "abc":
        with_gaps(db, doc_id)
    alone = await cost_of(db, statuses(), reports("a", "c"))  # type: ignore[arg-type]
    facts = ReportStatuses.facts

    async def broken(self: ReportStatuses, s: Any, doc_ids: Any, *args: Any, **how: Any) -> Any:
        if "b" in doc_ids:
            raise KeyError("secret text of the Report")
        return await facts(self, s, doc_ids, *args, **how)

    monkeypatch.setattr(ReportStatuses, "facts", broken)
    found = await cost_of(db, statuses(), reports("a", "b", "c"))  # type: ignore[arg-type]
    assert found == alone.model_copy(update={"not_now": 1})
    assert found.reports == 2 and found.cost_inr > 0


async def test_it_says_how_many_were_in_a_batch(db: Database) -> None:  # noqa: F811
    """Their Retry is an ordinary run, which that Batch's limit does not hold."""
    stopped_report(db, "a")
    db.batch("done")
    db.report("b", link_status="linked")
    db.run("b", "run-b", batch_id="done")
    db.read("b", "run-b", but={"quality": FAILED})
    assert (await cost_of(db, statuses(), reports("a", "b"))).from_batch == 1  # type: ignore[arg-type]


async def test_prompts_and_models_are_read_once_for_all(
    db: Database, audited: list[dict[str, Any]]  # noqa: F811
) -> None:
    for doc_id in "abc":
        with_gaps(db, doc_id)
    read: list[str] = []

    async def keys() -> dict[str, object]:
        read.append("keys")
        if len(read) == 1:
            raise OSError("the file store is away for a moment")
        return {"llm_pinned": None}

    await press(db, reports("a", "b", "c"), inr=10_000, step_keys=keys)
    assert len(read) == 2, "the one that failed, and one for the rest"


async def test_a_cost_that_rises_between_two_reports_stays_within_what_was_accepted(
    db: Database, audited: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    for doc_id in "ab":
        with_gaps(db, doc_id)
    chosen = reports("a", "b")
    shown = await cost_of(db, statuses(), chosen)  # type: ignore[arg-type]
    commit = Database.commit

    async def dearer(self: Database) -> None:
        """Another call of this Report is paid for while the first one is asked for."""
        if not self.sync.get(LlmUsageEvent, "late"):
            self.add(LlmUsageEvent(
                id="late", doc_id="b", operation="semantic_classify", model="m",
                stage_run_id=f"b-semantic-{PLAN.index('semantic')}", source="semantic_classify",
                input_tokens=5_000_000, output_tokens=0, duration_ms=1, status="ok"))
        await commit(self)

    monkeypatch.setattr(Database, "commit", dearer)
    done = await press(db, chosen, inr=shown.cost_inr)
    assert [r.outcome for r in done.reports] == ["started", "cost_not_accepted"]
    assert done.reports[1].cost_inr is not None
    assert done.reports[1].cost_inr > shown.cost_inr / 2


async def test_a_retry_of_a_batch_cannot_be_joined(db: Database) -> None:  # noqa: F811
    stopped_report(db, "a")
    db.batch("b", "running")
    db.run("a", "again", at=70, retry_of="run-a", batch_id="b", **OPEN | {"plan": ["ocr"]})
    (step,) = (await listed(db)).steps
    assert step.being_processed


# --- the route, when it breaks off --------------------------------------------


class Pressed:
    def __init__(self) -> None:
        self.refunded = self.flushed = 0

    async def flush(self) -> None:
        self.flushed += 1


@pytest.fixture
def pressed(monkeypatch: pytest.MonkeyPatch) -> Pressed:
    now = Pressed()

    async def admit(limits: object, user_id: str) -> Any:
        return SimpleNamespace(window_start=None)

    async def refund(limits: object, bucket: str, user_id: str, **_: object) -> None:
        now.refunded += 1

    monkeypatch.setattr(stopped_router, "admit_retry", admit)
    monkeypatch.setattr(stopped_router, "refund", refund)
    monkeypatch.setattr(stopped_router, "set_quota_headers", lambda response, quota: None)
    return now


@pytest.mark.parametrize(("breaks_after", "refunded", "flushed"), [(1, 0, 1), (0, 1, 0)])
async def test_what_was_started_counts_and_is_sent_when_the_press_breaks_off(
    db: Database, audited: list[dict[str, Any]], pressed: Pressed,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch, breaks_after: int, refunded: int, flushed: int,
) -> None:
    for doc_id in "ab":
        stopped_report(db, doc_id)
    db.sync.commit()
    calls: list[int] = []

    async def rollback(self: Database) -> None:
        calls.append(1)
        if len(calls) > 1 + breaks_after:  # the first is the route's own
            raise ConnectionError("Postgres has gone")
        self.sync.rollback()

    monkeypatch.setattr(Database, "rollback", rollback)
    if not breaks_after:
        async def nothing(*_: object, **__: object) -> Any:
            raise NothingToRetry("a")
        monkeypatch.setattr(service, "retry_processing", nothing)
    with pytest.raises(ConnectionError):
        await stopped_router.retry_stopped_steps(
            RetryStoppedIn(kind="timed_out"), db, "ana", RESOLVER, pressed,  # type: ignore[arg-type]
            statuses(), None, None, "c")  # type: ignore[arg-type]
    assert (pressed.refunded, pressed.flushed) == (refunded, flushed)
