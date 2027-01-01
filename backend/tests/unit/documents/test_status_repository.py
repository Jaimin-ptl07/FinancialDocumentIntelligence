"""The reads of a Report's status, and the Retry, over their real SQL on SQLite.
Postgres' locks are for `tests/integration/documents/test_processing_api.py`."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from fdi.infrastructure.db.base import Base
from fdi.modules.documents import REGISTRY
from fdi.modules.documents.domain.keys import derived_input_hash
from fdi.modules.documents.models import (
    Document,
    OcrOperation,
    PaidAnswer,
    ProcessingRun,
    ServiceHealth,
    StageRun,
)
from fdi.modules.documents.pipeline.failures import DEFAULT_RULES
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.status import StatusRepository
from fdi.modules.documents.services.processing import ReportBusy, ReportGone, request_processing
from fdi.modules.documents.services.report_facts import status_facts
from fdi.modules.documents.services.report_retry import NothingToRetry, retry_processing
from fdi.modules.documents.services.report_statuses import ReportStatuses, StatusSettings, StepKeys
from fdi.modules.facts.models import FinancialProjection
from fdi.modules.usage import UsagePrices
from fdi.modules.usage.models import LlmUsageEvent, OcrUsageEvent
from tests.unit.companies.sqlite_session import AsyncOverSync
from tests.unit.documents.report_rows import PLAN, RESOLVER

T0 = datetime(2027, 1, 1, tzinfo=UTC)
PRICES = UsagePrices(input_usd_per_mtok=1.0, output_usd_per_mtok=1.0)


class Database(AsyncOverSync):
    async def scalars(self, *args: Any, **kw: Any) -> Any:
        return self.sync.scalars(*args, **kw)

    def report(self, doc_id: str, **columns: object) -> None:
        self.add(Document(id=doc_id, checksum=doc_id, filename=f"{doc_id}.pdf", **columns))
        self.sync.flush()

    def run(self, doc_id: str, run_id: str, at: int = 0, **columns: object) -> None:
        ended = {"finished_at": T0, "outcome": "with_gaps"} | columns
        self.add(ProcessingRun(
            id=run_id, doc_id=doc_id, from_stage="ocr", plan=list(PLAN),
            requested_at=T0 + timedelta(minutes=at), **ended))
        self.sync.flush()

    def step(self, doc_id: str, stage: str, status: str, at: int, *, run: str | None,
             **columns: object) -> str:
        when = T0 + timedelta(minutes=at)
        step_id = f"{doc_id}-{stage}-{at}"
        done = {"artifact_key": f"k/{step_id}", "output_hash": step_id,
                "input_hash": "in"} if status == "done" else {}
        self.add(StageRun(
            id=step_id, doc_id=doc_id, stage_name=stage, status=status, processing_run_id=run,
            created_at=when, started_at=when, updated_at=when, **done | columns))
        self.sync.flush()
        return step_id

    def read(self, doc_id: str, run: str | None, *, but: dict[str, Any] | None = None) -> None:
        """Every step done, one a minute, but those that end as given."""
        for at, stage in enumerate(PLAN):
            self.step(doc_id, stage, at=at, run=run,
                      **{"status": "done"} | (but or {}).get(stage, {}))


@pytest.fixture
def db() -> Iterator[Database]:
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _functions(connection: Any, _: object) -> None:
        connection.create_function(
            "clock_timestamp", 0, lambda: datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f"))
        connection.create_function("clock_timestamp_later", 7, lambda *interval: (
            datetime.now(UTC) + timedelta(seconds=interval[-1])).strftime("%Y-%m-%d %H:%M:%S.%f"))
        connection.create_function("hashtextextended", 2, lambda text, seed: 0)
        connection.create_function("pg_advisory_xact_lock", 1, lambda key: None)
        connection.create_function("set_config", 3, lambda name, value, is_local: value)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _intervals(conn: object, cursor: object, statement: str, parameters: object,
                   context: object, many: bool) -> tuple[str, object]:
        """SQLite cannot add an interval to a time."""
        return statement.replace(
            "clock_timestamp() + make_interval(", "clock_timestamp_later("), parameters

    Base.metadata.create_all(engine, tables=[m.__table__ for m in (  # type: ignore[misc]
        Document, ProcessingRun, StageRun, PaidAnswer, OcrOperation, ServiceHealth,
        FinancialProjection, LlmUsageEvent, OcrUsageEvent)])
    with engine.begin() as connection:  # SQLite's are over every row: Postgres' partial ones
        connection.exec_driver_sql("DROP INDEX uq_processing_run_open")
        connection.exec_driver_sql("DROP INDEX uq_stage_run_open")
    with Session(engine) as session:
        yield Database(session)
    engine.dispose()


FAILED = {"status": "failed", "error": "psycopg: boom", "error_kind": "timed_out"}
GAPS = {"gaps": {"sections": ["Risks"]}}


async def test_it_reads_the_latest_of_each_step_over_all_runs(db: Database) -> None:
    db.report("a", link_status="linked")
    db.run("a", "first", cost_inr=3)
    db.read("a", "first")
    db.run("a", "second", at=60, cost_inr=2)
    for at in (61, 62):
        db.step("a", "chunks", run="second", at=at, **FAILED)

    found = (await StatusRepository(db).reports(["a", "gone"]))  # type: ignore[arg-type]

    assert set(found) == {"a"}
    chunks = found["a"].steps["chunks"]
    assert (chunks.latest.id, chunks.latest.same_kind) == ("a-chunks-62", 2)
    assert chunks.done is not None and chunks.done.run_id == "first"
    assert [run.id for run in found["a"].runs] == ["first", "second"]
    assert found["a"].runs_cost_inr == 5
    assert "boom" not in repr(found), "no technical text is read"


async def test_it_counts_the_reports_ahead(db: Database) -> None:
    still = {"finished_at": None, "outcome": None}
    for at, doc_id in enumerate("abc"):
        db.report(doc_id)
        db.run(doc_id, f"run-{doc_id}", at=at, **still)
    found = await StatusRepository(db).reports(["a", "b", "c"])  # type: ignore[arg-type]
    assert [found[doc_id].ahead for doc_id in "abc"] == [0, 1, 2]


async def test_figures_of_an_old_report_are_read_from_where_they_are(db: Database) -> None:
    for doc_id, count in (("a", 7), ("b", 0), ("c", None)):
        db.report(doc_id)
        if count is not None:
            db.add(FinancialProjection(
                doc_id=doc_id, projection_key="k", status="projected", reason="",
                observation_count=count, diagnostics={}))
            db.sync.flush()
    found = await StatusRepository(db).reports(["a", "b", "c"])  # type: ignore[arg-type]
    assert {doc_id: rows.figures_stored for doc_id, rows in found.items()} == {
        "a": True, "b": False, "c": False}


async def test_costs_are_told_apart_by_step_and_by_time(db: Database) -> None:
    db.report("a")
    old = db.step("a", "semantic", "done", 0, run=None)
    old_ocr = db.step("a", "ocr", "done", 1, run=None)
    db.run("a", "first")
    new = db.step("a", "semantic", "done", 2, run="first")
    for n, step in enumerate((old, old, new)):
        db.add(LlmUsageEvent(
            id=str(n), doc_id="a", stage_run_id=step, operation="semantic_classify",
            model="m", source="semantic_classify",
            input_tokens=1_000_000, output_tokens=0, duration_ms=1, status="ok"))
    db.add(OcrUsageEvent(id="o", doc_id="a", stage_run_id=old_ocr, page_count=40,
                         azure_model="m", duration_ms=1))
    db.sync.flush()
    ledger = RegistryRepository(db)  # type: ignore[arg-type]

    costs = (await ledger.step_costs(["a"], prices=PRICES))["a"]
    assert sorted((c["in_run"], c["calls"], c["cost_usd"]) for c in costs) == [
        (False, 2, 2.0), (True, 1, 1.0)]
    assert await ledger.typical_step_costs(prices=PRICES) == {"semantic": 3.0}
    assert await ledger.ocr_pages(["a"]) == ({"a": 40}, {"a": 40})


async def test_the_company_page_reads_all_its_reports_at_once(db: Database) -> None:
    for doc_id in "ab":
        db.report(doc_id)
        db.step(doc_id, "basis", "done", 0, run=None)
        db.step(doc_id, "basis", "done", 1, run=None)
        db.step(doc_id, "basis", "running", 2, run=None)
    registry = RegistryRepository(db)  # type: ignore[arg-type]
    assert await registry.latest_results(["a", "b"], ["basis", "issuer"]) == {
        ("a", "basis"): "k/a-basis-1", ("b", "basis"): "k/b-basis-1"}
    assert await registry.latest_statuses(["a", "b"]) == (
        {"a": {"basis": "running"}, "b": {"basis": "running"}},
        {("a", "basis"), ("b", "basis")})
    assert await registry.processing_plans(["a"]) == {}


# --- the whole status ---------------------------------------------------------


class Files:
    """The store: every `ast` has three sections."""

    async def get_artifact(self, key: str, output_hash: str | None) -> object:
        return {"sections": [{}, {}, {}]}


def statuses(step_keys: StepKeys | None = None) -> ReportStatuses:
    return ReportStatuses(REGISTRY, RESOLVER, Files(), StatusSettings(  # type: ignore[arg-type]
        prices=PRICES, usd_to_inr=90.0, page_price_inr=1.0, rules=DEFAULT_RULES,
        time_zone=UTC), step_keys)


@pytest.fixture
def no_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    async def now(self: StatusRepository) -> datetime:
        return T0 + timedelta(hours=1)

    monkeypatch.setattr(StatusRepository, "now", now)


def with_gaps(db: Database, doc_id: str) -> None:
    """Processed for 180 rupees of sections, of which one could not be read."""
    db.report(doc_id, link_status="linked")
    db.run(doc_id, f"run-{doc_id}", cost_inr=200)
    db.read(doc_id, f"run-{doc_id}", but={"semantic": GAPS})
    for n in range(2):
        db.add(LlmUsageEvent(
            id=f"{doc_id}{n}", doc_id=doc_id, operation="semantic_classify", model="m",
            stage_run_id=f"{doc_id}-semantic-{PLAN.index('semantic')}", source="semantic_classify",
            input_tokens=1_000_000, output_tokens=0, duration_ms=1, status="ok"))
    db.sync.flush()


@pytest.mark.usefixtures("no_clock")
async def test_a_gap_costs_all_of_the_step_when_its_prompt_has_changed(db: Database) -> None:
    with_gaps(db, "a")
    unknown = (await statuses().of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert unknown.can_retry and unknown.cost_inr == 200
    assert unknown.retry_cost_inr is not None and unknown.retry_cost_inr >= 180

    semantic = REGISTRY.get("semantic")
    step = await db.get(StageRun, f"a-semantic-{PLAN.index('semantic')}")
    ast = await db.get(StageRun, f"a-ast-{PLAN.index('ast')}")
    services = {"llm_pinned": None}
    made_from = derived_input_hash([ast.output_hash])
    if material := semantic.key_material(services):
        made_from = derived_input_hash([made_from, material])
    step.input_hash, step.stage_version = made_from, semantic.version
    db.sync.flush()

    async def keys() -> dict[str, object]:
        return services

    same = (await statuses(keys).of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert same.retry_cost_inr == 90, "one missing answer at the average price"


@pytest.mark.usefixtures("no_clock")
async def test_progress_counts_the_sections_that_are_answered(db: Database) -> None:
    db.report("a")
    db.run("a", "first", finished_at=None, outcome=None)
    for at, stage in enumerate(("ocr", "normalize", "ast")):
        db.step("a", stage, "done", at, run="first")
    db.step("a", "semantic", "running", 4, run="first", input_hash="in")
    for n in range(2):
        db.add(PaidAnswer(id=str(n), doc_id="a", stage_name="semantic",
                          request_hash=str(n), answer="NOTES"))
    db.sync.flush()

    shown = (await statuses().of(db, ["a"]))["a"]  # type: ignore[arg-type]

    assert shown.message == "Reading sections: 2 of 3"
    assert shown.progress is not None and shown.progress.total == 3


@pytest.mark.usefixtures("no_clock")
async def test_many_reports_take_as_many_queries_as_one(db: Database) -> None:
    sent: list[str] = []
    for doc_id in ("a", "b", "c"):
        with_gaps(db, doc_id)
    event.listen(db.sync.get_bind(), "before_cursor_execute",
                 lambda *args: sent.append(args[2]))

    await statuses().of(db, ["a"])  # type: ignore[arg-type]
    for_one = len(sent)
    shown = await statuses().of(db, ["a", "b", "c"])  # type: ignore[arg-type]

    assert set(shown) == {"a", "b", "c"}
    assert len(sent) == 2 * for_one


# --- the Retry ----------------------------------------------------------------


async def queued(db: Database, doc_id: str = "a") -> list[str]:
    return sorted(s.stage_name for s in await db.scalars(
        select(StageRun).where(
            StageRun.doc_id == doc_id, StageRun.status == "queued")))


async def retry(db: Database, doc_id: str = "a") -> Any:
    return await retry_processing(
        db, RESOLVER, doc_id=doc_id, user_id="ana")  # type: ignore[arg-type]


async def test_a_retry_asks_for_what_failed_or_is_missing_in_one_run(db: Database) -> None:
    db.report("a")
    db.run("a", "first")
    db.read("a", "first", but={"semantic": GAPS, "quality": FAILED})

    requested = await retry(db)
    again = await retry(db)

    assert requested.created and not again.created and again.run_id == requested.run_id
    run = await db.get(ProcessingRun, requested.run_id)
    assert run.retry_of == "first" and run.requested_by == "ana"
    assert await queued(db) == ["quality", "semantic"]


async def test_an_ordinary_request_that_joins_a_retry_adds_no_gap_to_fill(db: Database) -> None:
    """It would be paid for without the person having been told. But a Retry has asked for
    every gap already."""
    db.report("a")
    db.run("a", "first")
    db.read("a", "first", but={"semantic": GAPS, "fog_mapping": {"gaps": {"line_groups": [
        {"title": "Tax", "basis": "consolidated"}]}}})
    await retry(db)
    asked = await queued(db)
    await request_processing(db, RESOLVER, doc_id="a",  # type: ignore[arg-type]
                             from_stage="graph")
    assert {"semantic", "fog_mapping"} <= set(asked)
    facts = status_facts((await StatusRepository(db).reports(["a"]))["a"],  # type: ignore[arg-type]
                         RESOLVER, outages={})
    assert [s.name for s in facts.steps if s.gaps and s.latest is not None
            and s.latest.status == "done"] == []


async def test_what_cannot_be_retried_is_refused(db: Database) -> None:
    with pytest.raises(ReportGone):
        await retry(db)
    db.report("a")
    db.run("a", "first")
    db.read("a", "first")
    with pytest.raises(NothingToRetry):
        await retry(db)
    db.run("a", "second", at=60, finished_at=None, outcome=None)
    with pytest.raises(ReportBusy):
        await retry(db)


async def test_an_old_report_is_retried_without_a_run_to_name(db: Database) -> None:
    db.report("a")
    db.step("a", "ocr", run=None, at=0, **FAILED)
    requested = await retry(db)
    run = await db.get(ProcessingRun, requested.run_id)
    assert run.retry_of is None and await queued(db) == ["ocr"]
