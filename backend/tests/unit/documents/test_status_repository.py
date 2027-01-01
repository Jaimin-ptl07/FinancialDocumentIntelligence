"""The reads of a Report's status, and the Retry, over their real SQL on SQLite.
Postgres' locks are for `tests/integration/documents/test_processing_api.py`."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from fdi.infrastructure.db.base import Base
from fdi.modules.companies.models import Company
from fdi.modules.documents import REGISTRY, batch_router
from fdi.modules.documents.batch_schemas import REPORTS_PER_PAGE
from fdi.modules.documents.domain.health import PAID_STAGES
from fdi.modules.documents.domain.keys import derived_input_hash
from fdi.modules.documents.models import (
    Document,
    OcrOperation,
    PaidAnswer,
    ProcessingBatch,
    ProcessingRun,
    ServiceHealth,
    StageRun,
)
from fdi.modules.documents.pipeline.failures import DEFAULT_RULES
from fdi.modules.documents.repositories.batches import BatchReport, BatchRepository
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.status import StatusRepository
from fdi.modules.documents.services import batches
from fdi.modules.documents.services.processing import (
    HeldByBatch,
    ReportBusy,
    ReportGone,
    request_processing,
)
from fdi.modules.documents.services.report_facts import status_facts, steps_to_retry
from fdi.modules.documents.services.report_retry import (
    AcceptedCost,
    CostNotAccepted,
    NothingToRetry,
    retry_processing,
)
from fdi.modules.documents.services.report_statuses import ReportStatuses, StatusSettings, StepKeys
from fdi.modules.facts.models import FinancialProjection
from fdi.modules.llmops import PinnedVersions
from fdi.modules.llmops.services.resolver import degraded_versions
from fdi.modules.usage import UsagePrices
from fdi.modules.usage.models import LlmUsageEvent, OcrUsageEvent
from fdi.shared.llm.call import ModelChoice, Operation
from tests.unit.companies.sqlite_session import AsyncOverSync
from tests.unit.documents.report_rows import PLAN, RESOLVER

T0 = datetime(2027, 1, 1, tzinfo=UTC)
PRICES = UsagePrices(input_usd_per_mtok=1.0, output_usd_per_mtok=1.0)


class Database(AsyncOverSync):
    async def scalars(self, *args: Any, **kw: Any) -> Any:
        return self.sync.scalars(*args, **kw)

    async def commit(self) -> None:
        self.sync.commit()

    async def rollback(self) -> None:
        self.sync.rollback()

    def report(self, doc_id: str, **columns: object) -> None:
        self.add(Document(id=doc_id, checksum=doc_id, filename=f"{doc_id}.pdf", **columns))
        self.sync.flush()

    def run(self, doc_id: str, run_id: str, at: int = 0, **columns: object) -> None:
        ended = {"finished_at": T0, "outcome": "with_gaps", "plan": list(PLAN)} | columns
        self.add(ProcessingRun(
            id=run_id, doc_id=doc_id, from_stage="ocr",
            requested_at=T0 + timedelta(minutes=at), **ended))
        self.sync.flush()

    def batch(self, batch_id: str, status: str = "finished") -> None:
        self.add(ProcessingBatch(
            id=batch_id, name=f"Batch {batch_id}", owner_id="admin", status=status,
            spending_limit_inr=100,
            pause_reason="person" if status == "paused" else None,
            finished_at=T0 if status == "finished" else None))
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
        connection.create_function("clock_timestamp_before", 7, lambda *interval: (
            datetime.now(UTC) - timedelta(seconds=interval[-1])).strftime("%Y-%m-%d %H:%M:%S.%f"))
        connection.create_function("greatest", -1, lambda *values: max(
            (v for v in values if v is not None), default=None))
        connection.create_function("hashtextextended", 2, lambda text, seed: 0)
        connection.create_function("pg_advisory_xact_lock", 1, lambda key: None)
        connection.create_function("set_config", 3, lambda name, value, is_local: value)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _intervals(conn: object, cursor: object, statement: str, parameters: object,
                   context: object, many: bool) -> tuple[str, object]:
        """SQLite cannot add an interval to a time."""
        for sign, name in (("+", "later"), ("-", "before")):
            statement = statement.replace(
                f"clock_timestamp() {sign} make_interval(", f"clock_timestamp_{name}(")
        return statement, parameters

    Base.metadata.create_all(engine, tables=[m.__table__ for m in (  # type: ignore[misc]
        Company, Document, ProcessingBatch, ProcessingRun, StageRun, PaidAnswer, OcrOperation,
        ServiceHealth,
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
    assert chunks.latest.id == "a-chunks-62"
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


async def test_only_what_goes_first_is_ahead(db: Database) -> None:
    """Everyday Reports go before Batches, and one that is held back before nobody."""
    still = {"finished_at": None, "outcome": None}
    db.batch("held", "paused")
    db.batch("runs", "running")
    for at, (doc_id, batch) in enumerate((
            ("a", "held"), ("b", "runs"), ("c", None), ("d", "runs"), ("e", "runs"), ("f", None))):
        db.report(doc_id)
        db.run(doc_id, f"run-{doc_id}", at=3 if doc_id == "e" else at, batch_id=batch, **still)
    found = await StatusRepository(db).reports(list("abcdef"))  # type: ignore[arg-type]
    assert {doc_id: found[doc_id].ahead for doc_id in "bcdef"} == {
        "b": 2, "c": 0, "d": 3, "e": 4, "f": 1}
    batch = found["a"].runs[0].batch
    assert batch is not None and (batch.name, batch.held) == ("Batch held", True)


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
    assert await ledger.usual_step_costs(prices=PRICES) == {"semantic": [
        {"calls": 3, "cost_usd": 3.0, "input_tokens": 3_000_000, "output_tokens": 0}]
    }, "all on one input"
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

    def __init__(self) -> None:
        self.read: list[str] = []

    async def get_artifact(self, key: str, output_hash: str | None) -> object:
        self.read.append(key)
        return {"sections": [{}, {}, {}]}


def statuses(step_keys: StepKeys | None = None, files: Files | None = None) -> ReportStatuses:
    return ReportStatuses(REGISTRY, RESOLVER, files or Files(), StatusSettings(  # type: ignore[arg-type]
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

    await made_from(db, "a", {"llm_pinned": None})
    files = Files()
    same = (await statuses(using(None), files).of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert same.retry_cost_inr == 90, "one missing answer at the average price"
    assert files.read == [], "how many sections there are does not matter to a gap"


async def made_from(db: Database, doc_id: str, services: dict[str, object]) -> None:
    """Its sections were read with these prompts and models."""
    semantic = REGISTRY.get("semantic")
    step = await db.get(StageRun, f"{doc_id}-semantic-{PLAN.index('semantic')}")
    ast = await db.get(StageRun, f"{doc_id}-ast-{PLAN.index('ast')}")
    inputs = derived_input_hash([ast.output_hash])
    if material := semantic.key_material(services):
        inputs = derived_input_hash([inputs, material])
    step.input_hash, step.stage_version = inputs, semantic.version
    db.sync.flush()


def using(pinned: PinnedVersions | None) -> StepKeys:
    async def keys() -> dict[str, object]:
        return {"llm_pinned": pinned}

    return keys


def model_at(usd_per_mtok: float) -> PinnedVersions:
    """Another model than the one the calls on record were made with, for every step."""
    choice = ModelChoice(version=2, deployment="d", model="dear", temperature=0.0,
                         input_usd_per_mtok=usd_per_mtok, output_usd_per_mtok=usd_per_mtok)
    models = {op.value: choice for op in (Operation.SEMANTIC_CLASSIFY, Operation.FOG_MAPPING)}
    return PinnedVersions({}, models, off_seed_models=frozenset(models))


@pytest.mark.usefixtures("no_clock")
async def test_after_a_switch_to_a_dearer_model_gaps_cost_its_price(db: Database) -> None:
    """All three sections are read again, at 900 rupees each and not at 90."""
    with_gaps(db, "a")
    cost = (await statuses(using(model_at(10))).of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert cost.retry_cost_inr == 2700
    assert "at the price of the model in use now" in (cost.retry_cost_basis or "")

    await made_from(db, "a", {"llm_pinned": model_at(10)})
    cost = (await statuses(using(model_at(10))).of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert cost.retry_cost_inr == 900, "one answer, and those before it cost less"


@pytest.mark.usefixtures("no_clock")
async def test_a_cheaper_model_does_not_lower_what_is_shown(db: Database) -> None:
    with_gaps(db, "a")
    cost = (await statuses(using(model_at(0.1))).of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert cost.retry_cost_inr == 270


@pytest.mark.usefixtures("no_clock")
async def test_after_a_switch_to_a_dearer_model_a_stopped_step_costs_its_price(
    db: Database,
) -> None:
    """Also `fog_mapping`, which is made again behind it, and counts as it cost before."""
    made_again(db, "a", "quality")
    db.step("a", "semantic", run=None, at=62, **FAILED)
    spent(db, "a", "semantic", PLAN.index("semantic"))
    spent(db, "a", "fog_mapping", PLAN.index("fog_mapping"))
    before = (await statuses().of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert before.retry_cost_inr == 270 + 90
    cost = (await statuses(using(model_at(10))).of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert cost.retry_cost_inr == 2700 + 900


@pytest.mark.usefixtures("no_clock")
async def test_what_other_reports_cost_is_taken_at_the_price_of_now(db: Database) -> None:
    db.report("other")
    for stage in ("semantic", "fog_mapping"):
        db.step("other", stage, "done", 0, run=None)
        spent(db, "other", stage, 0)
    db.report("a")
    db.step("a", "ocr", run=None, at=0, **FAILED)
    before = (await statuses().of(db, ["a"]))["a"]  # type: ignore[arg-type]
    cost = (await statuses(using(model_at(10))).of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert before.retry_cost_inr is not None and cost.retry_cost_inr is not None
    assert cost.retry_cost_inr - before.retry_cost_inr == 2 * (900 - 90)


@pytest.mark.usefixtures("no_clock")
async def test_a_model_without_a_price_makes_the_cost_unknown(db: Database) -> None:
    with_gaps(db, "a")
    made_again(db, "b", "quality")
    spent(db, "b", "semantic", PLAN.index("semantic"))
    shown = await statuses(using(model_at(0))).of(db, ["a", "b"])  # type: ignore[arg-type]
    for doc_id in "ab":
        assert shown[doc_id].can_retry and shown[doc_id].retry_cost_inr is None
        assert "no price on record" in (shown[doc_id].retry_cost_basis or "")


@pytest.mark.usefixtures("no_clock")
async def test_the_cost_is_unknown_while_the_model_in_use_cannot_be_read(db: Database) -> None:
    async def away() -> dict[str, object]:
        raise ConnectionError("the store is away")

    with_gaps(db, "a")
    shown = (await statuses(away).of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert shown.can_retry and shown.retry_cost_inr is None


@pytest.mark.usefixtures("no_clock")
async def test_no_file_is_read_for_a_cost_that_cannot_be_told(db: Database) -> None:
    """With the store away each Report would wait for it, and its cost stay unknown."""
    async def away() -> dict[str, object]:
        raise ConnectionError("the store is away")

    for doc_id in "ab":
        made_again(db, doc_id, "quality")
        db.step(doc_id, "semantic", run=None, at=62, **FAILED)
    files = Files()
    shown = await statuses(away, files).of(db, ["a", "b"])  # type: ignore[arg-type]
    assert [shown[doc_id].retry_cost_inr for doc_id in "ab"] == [None, None]
    assert files.read == []


@pytest.mark.usefixtures("no_clock")
async def test_the_price_of_a_model_that_only_stands_in_is_not_shown(db: Database) -> None:
    """The registry could not be read, so the settings' model was given instead."""
    with_gaps(db, "a")
    choice = ModelChoice(version=1, deployment="d", model="m", temperature=0.0,
                         input_usd_per_mtok=1.0, output_usd_per_mtok=1.0)
    stands_in = degraded_versions(PinnedVersions({}, {op.value: choice for op in Operation}))
    shown = (await statuses(using(stands_in)).of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert shown.can_retry and shown.retry_cost_inr is None
    assert "which model is in use could not be read" in (shown.retry_cost_basis or "")


@pytest.mark.usefixtures("no_clock")
async def test_calls_without_tokens_do_not_make_it_free(db: Database) -> None:
    db.report("a")
    db.run("a", "first")
    db.read("a", "first", but={"semantic": GAPS})
    spent(db, "a", "semantic", PLAN.index("semantic"), tokens=0)
    shown = (await statuses().of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert shown.can_retry and shown.retry_cost_inr is None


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


def made_again(db: Database, doc_id: str, stopped: str) -> None:
    """An old Report: `ast` was made again, and what follows it never heard of it. Then
    `stopped` failed."""
    db.report(doc_id, link_status="linked")
    db.read(doc_id, None)
    db.step(doc_id, "ast", "done", 60, run=None)
    db.step(doc_id, stopped, run=None, at=61, **FAILED)


def spent(db: Database, doc_id: str, stage: str, at: int, *, calls: int = 1,
          tokens: int = 1_000_000) -> None:
    for n in range(calls):
        db.add(LlmUsageEvent(
            id=f"{doc_id}-{stage}-{at}-{n}", doc_id=doc_id, operation="semantic_classify",
            model="m", stage_run_id=f"{doc_id}-{stage}-{at}", source="semantic_classify",
            input_tokens=tokens, output_tokens=0, duration_ms=1, status="ok"))
    db.sync.flush()


@pytest.mark.usefixtures("no_clock")
@pytest.mark.parametrize("stopped", ["knowledge", "index", "quality", "normalize", "facts"])
async def test_the_cost_covers_every_paid_step_the_retry_would_make(
    db: Database, stopped: str
) -> None:
    """Also those before the stopped step whose input has changed."""
    made_again(db, "a", stopped)
    for stage in ("semantic", "fog_mapping"):
        spent(db, "a", stage, PLAN.index(stage))
    basis = (await statuses().of(db, ["a"]))["a"].retry_cost_basis  # type: ignore[arg-type]
    words = {"semantic": "the sections", "fog_mapping": "the lines", "ocr": "the PDF"}
    shown = {stage for stage, word in words.items() if word in (basis or "")}

    steps = steps_to_retry(status_facts(
        (await StatusRepository(db).reports(["a"]))["a"],  # type: ignore[arg-type]
        RESOLVER, outages={}))
    planned: set[str] = set()
    for step in steps:
        asked = await request_processing(
            db, RESOLVER, doc_id="a", from_stage=step)  # type: ignore[arg-type]
        planned |= set((await db.get(ProcessingRun, asked.run_id)).plan)
    assert shown == PAID_STAGES & planned
    assert stopped not in ("knowledge", "index") or "semantic" in shown


@pytest.mark.usefixtures("no_clock")
async def test_a_long_report_is_not_shown_the_cost_of_a_short_one(db: Database) -> None:
    """Three sections at 90 rupees each, though the other Report had one."""
    db.report("short")
    db.step("short", "semantic", "done", 0, run=None)
    spent(db, "short", "semantic", 0)
    made_again(db, "a", "quality")
    db.step("a", "semantic", run=None, at=62, **FAILED)

    spent(db, "a", "fog_mapping", PLAN.index("fog_mapping"))  # its lines are read again too

    cost = (await statuses().of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert cost.retry_cost_inr == 270 + 90
    assert cost.retry_cost_basis is not None and cost.retry_cost_basis.startswith("About")

    spent(db, "a", "semantic", 62, tokens=5_000_000)  # 450 rupees, without a result
    cost = (await statuses().of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert cost.retry_cost_inr is not None and cost.retry_cost_inr >= 450 + 90


@pytest.mark.usefixtures("no_clock")
async def test_attempts_an_outage_ended_do_not_count(db: Database) -> None:
    """Attempt 2 was made three times, twice while Azure was away."""
    db.report("a")
    db.run("a", "first", finished_at=None, outcome=None)
    away = {"status": "failed", "error_kind": "unavailable"}
    for at, attempt in enumerate((1, 2, 2, 2)):
        db.step("a", "ocr", run="first", at=at, attempt=attempt, **away)
    db.step("a", "ocr", "queued", 4, run="first", attempt=3)
    ocr = (await StatusRepository(db).reports(["a"]))["a"].steps["ocr"]  # type: ignore[arg-type]
    assert ocr.failed is not None and ocr.failed.same_kind == 2


ANY_COST = AcceptedCost(inr=1e9, unknown=True)

# --- the Retry ----------------------------------------------------------------


async def queued(db: Database, doc_id: str = "a") -> list[str]:
    return sorted(s.stage_name for s in await db.scalars(
        select(StageRun).where(
            StageRun.doc_id == doc_id, StageRun.status == "queued")))


async def retry(
    db: Database, doc_id: str = "a", *, accepted: AcceptedCost = ANY_COST
) -> Any:
    return await retry_processing(
        db, RESOLVER, statuses(), doc_id=doc_id, user_id="ana",  # type: ignore[arg-type]
        accepted=accepted)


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


@pytest.mark.usefixtures("no_clock")
@pytest.mark.parametrize(("accepted", "asked"), [
    (AcceptedCost(), False), (AcceptedCost(inr=269), False), (AcceptedCost(unknown=True), False),
    (AcceptedCost(inr=270), True), (AcceptedCost(inr=269.995), True)])
async def test_a_retry_costs_no_more_than_was_accepted(
    db: Database, accepted: AcceptedCost, asked: bool
) -> None:
    with_gaps(db, "a")
    if asked:
        assert (await retry(db, accepted=accepted)).cost.inr == 270
        return
    with pytest.raises(CostNotAccepted) as refused:
        await retry(db, accepted=accepted)
    assert refused.value.processing.retry_cost_inr == 270
    assert await queued(db) == []


@pytest.mark.usefixtures("no_clock")
async def test_an_unknown_cost_is_accepted_as_such(db: Database) -> None:
    db.report("a")
    db.run("a", "first")
    db.read("a", "first", but={"semantic": GAPS})
    with pytest.raises(CostNotAccepted) as refused:
        await retry(db, accepted=AcceptedCost(inr=1000))
    assert refused.value.processing.retry_cost_inr is None
    assert (await retry(db, accepted=AcceptedCost(unknown=True))).steps == ("semantic",)


@pytest.mark.usefixtures("no_clock")
async def test_what_joins_an_open_retry_has_to_be_accepted_too(db: Database) -> None:
    db.report("a")
    db.run("a", "first")
    db.read("a", "first", but={"quality": FAILED})
    assert (await retry(db, accepted=AcceptedCost())).created, "it costs nothing"
    run = (await StatusRepository(db).reports(["a"]))["a"].runs[-1]  # type: ignore[arg-type]
    failed = db.step("a", "semantic", run=run.id, at=60 * 24 * 900, **FAILED)
    for row in await db.scalars(select(StageRun).where(StageRun.status == "queued")):
        row.available_at = None  # SQLite gives times without a zone
    shown = (await statuses().of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert shown.can_retry and shown.retry_cost_basis, "a press would ask for it"
    with pytest.raises(CostNotAccepted) as refused:
        await retry(db, accepted=AcceptedCost())
    assert refused.value.processing.can_retry
    joined = await retry(db)
    assert (joined.created, joined.steps) == (False, ("semantic",))
    (await db.get(StageRun, failed)).created_at = T0  # before what was asked for just now
    for row in await db.scalars(select(StageRun).where(StageRun.status == "queued")):
        row.available_at = None
    shown = (await statuses().of(db, ["a"]))["a"]  # type: ignore[arg-type]
    assert (shown.can_retry, shown.retry_cost_inr, shown.retry_cost_basis) == (False, None, None)


@pytest.mark.usefixtures("no_clock")
async def test_no_file_is_read_while_the_report_is_locked(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_gaps(db, "a")
    files, read_before, pins = Files(), [], []

    async def keys() -> dict[str, object]:
        pins.append(1)
        return {"llm_pinned": None}

    async def lock(self: object, doc_id: str) -> None:
        read_before.append((len(files.read), len(pins)))

    monkeypatch.setattr(RegistryRepository, "lock_document", lock)
    made = await retry_processing(
        db, RESOLVER, statuses(keys, files), doc_id="a", user_id="ana",  # type: ignore[arg-type]
        accepted=AcceptedCost(inr=270))
    assert made.cost.inr == 270
    assert read_before[0] == (1, 1) == (len(files.read), len(pins))


@pytest.mark.usefixtures("no_clock")
async def test_a_report_that_changed_before_it_was_locked_has_to_be_accepted_again(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_gaps(db, "a")

    async def lock(self: object, doc_id: str) -> None:
        db.step("a", "ast", "done", 90, run="run-a")

    with monkeypatch.context() as patched:
        patched.setattr(RegistryRepository, "lock_document", lock)
        with pytest.raises(CostNotAccepted) as refused:
            await retry(db)
    assert refused.value.processing.can_retry
    assert refused.value.processing.retry_cost_inr is None
    assert await queued(db) == []
    assert (await retry(db)).steps == ("semantic",)


@pytest.mark.usefixtures("no_clock")
async def test_progress_that_cannot_be_counted_refuses_no_retry(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker took `semantic` while the press for `fog_mapping` waited for the lock. How
    many sections there are is only shown then, and no part of the cost."""
    db.report("a", link_status="linked")
    db.run("a", "first")
    db.read("a", "first", but={"fog_mapping": {"gaps": {"line_groups": [
        {"title": "Tax", "basis": "consolidated"}]}}})
    spent(db, "a", "fog_mapping", PLAN.index("fog_mapping"))
    await retry(db)  # so that a Retry is open
    for row in await db.scalars(select(StageRun).where(StageRun.status == "queued")):
        row.status, row.error_kind, row.error = "failed", "timed_out", "x"
        row.available_at = None
    db.sync.flush()

    async def lock(self: object, doc_id: str) -> None:
        if await db.get(StageRun, "a-semantic-9000000") is None:
            run = (await StatusRepository(db).reports(["a"]))["a"].runs[-1]  # type: ignore[arg-type]
            db.step("a", "semantic", "running", 9_000_000, run=run.id, input_hash="in")

    monkeypatch.setattr(RegistryRepository, "lock_document", lock)
    assert (await retry(db)).steps == ("fog_mapping",)


@pytest.mark.usefixtures("no_clock")
async def test_the_ledger_is_read_once_and_only_when_it_is_needed(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What lacks the step that is asked for is not kept: it may be paid for any minute."""
    read: list[object] = []
    ledger: dict[str, object] = {}

    async def usual(self: object, *, prices: object) -> dict[str, object]:
        read.append(prices)
        return ledger

    monkeypatch.setattr(RegistryRepository, "usual_step_costs", usual)
    with_gaps(db, "a")
    reader = statuses()
    await reader.of(db, ["a"])  # type: ignore[arg-type]
    assert read == [], "its own cost is known"
    made_again(db, "b", "index")
    for _ in range(2):
        unknown = (await reader.of(db, ["b"]))["b"]  # type: ignore[arg-type]
        assert unknown.retry_cost_inr is None
    assert len(read) == 2
    for stage in ("semantic", "fog_mapping"):
        ledger[stage] = [{"calls": 1, "cost_usd": 1.0, "input_tokens": 0, "output_tokens": 0}]
    for _ in range(3):
        known = (await reader.of(db, ["b"]))["b"]  # type: ignore[arg-type]
        assert known.retry_cost_inr
    assert len(read) == 3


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


# --- a Retry from a Batch --------------------------------------------------------


async def from_batch(
    db: Database, doc_id: str = "a", *, batch_id: str = "b", accepted: AcceptedCost = ANY_COST
) -> Any:
    return await batches.retry_report(
        db, RESOLVER, statuses(), batch_id, doc_id, user_id="admin",  # type: ignore[arg-type]
        accepted=accepted)


def read_in_a_batch(db: Database, doc_id: str = "a") -> None:
    """Both of its paid steps have gaps, and `quality` stopped. The Batch has finished."""
    db.batch("b")
    db.report(doc_id)
    db.run(doc_id, "first", batch_id="b", batch_doc_id=doc_id, cost_inr=5)
    db.read(doc_id, "first", but={"semantic": GAPS, "quality": FAILED})


@pytest.mark.usefixtures("no_clock")
async def test_a_retry_from_a_batch_reopens_it(db: Database) -> None:
    read_in_a_batch(db)
    with pytest.raises(CostNotAccepted) as refused:
        await from_batch(db, accepted=AcceptedCost())
    assert refused.value.processing.can_retry
    batch = await db.get(ProcessingBatch, "b")
    assert batch.status == "finished"

    made = await from_batch(db)
    run = await db.get(ProcessingRun, made.run_id)
    assert (run.batch_id, run.batch_doc_id, run.retry_of) == ("b", "a", "first")
    assert (batch.status, batch.finished_at) == ("running", None) and batch.resumed_at
    assert await queued(db) == ["quality", "semantic"]
    again = await from_batch(db)
    assert (again.run_id, again.steps) == (made.run_id, ())


@pytest.mark.usefixtures("no_clock")
async def test_a_retry_of_a_batch_is_joined_by_nobody_else(db: Database) -> None:
    read_in_a_batch(db)
    await from_batch(db)
    with pytest.raises(HeldByBatch, match="Batch b.*is running"):
        await retry(db)


@pytest.mark.usefixtures("no_clock")
async def test_a_retry_from_the_page_is_not_the_batch_s(db: Database) -> None:
    read_in_a_batch(db)
    run = await db.get(ProcessingRun, (await retry(db)).run_id)
    assert (run.batch_id, run.batch_doc_id) == (None, None)
    assert (await db.get(ProcessingBatch, "b")).status == "finished"
    with pytest.raises(ReportBusy):
        await from_batch(db)


@pytest.mark.usefixtures("no_clock")
async def test_a_retry_in_a_paused_batch_waits_there(db: Database) -> None:
    read_in_a_batch(db)
    batch = await db.get(ProcessingBatch, "b")
    batch.status, batch.pause_reason, batch.finished_at = "paused", "person", None
    made = await from_batch(db)
    assert len(made.steps) == 2 and batch.status == "paused"
    assert (await from_batch(db)).run_id == made.run_id
    with pytest.raises(HeldByBatch, match="paused"):
        await retry(db)


@pytest.mark.usefixtures("no_clock")
async def test_a_refused_retry_says_what_is_true(db: Database) -> None:
    """Nothing of a held run is being processed, and no other Batch is asked to pay."""
    read_in_a_batch(db)
    db.batch("other", "running")
    still = {"finished_at": None, "outcome": None}
    db.run("a", "again", at=60, batch_id="b", batch_doc_id="a", **still)
    batch = await db.get(ProcessingBatch, "b")
    batch.status, batch.pause_reason, batch.finished_at = "paused", "person", None
    with pytest.raises(HeldByBatch, match="Batch b.*is paused"):
        await from_batch(db)
    (await db.get(ProcessingRun, "again")).batch_id = "other"
    with pytest.raises(HeldByBatch, match="Batch other.*is running$"):
        await from_batch(db)


@pytest.mark.parametrize("why", ["person", "spending_limit", None])
@pytest.mark.parametrize("accepted", [False, True])
async def test_a_paused_batch_does_not_hold_what_azure_has_accepted(
    db: Database, accepted: bool, why: str | None
) -> None:
    """It also goes before a Report that was added later. A draft (None) holds everything."""
    db.batch("b", "paused" if why else "draft")
    (await db.get(ProcessingBatch, "b")).pause_reason = why
    db.batch("later", "running")
    db.report("z")
    db.run("z", "last", at=9, batch_id="later", finished_at=None, outcome=None)
    db.report("a")
    db.run("a", "first", batch_id="b", finished_at=None, outcome=None)
    step = db.step("a", "ocr", "queued", 1, run="first")
    if accepted:
        db.add(OcrOperation(
            id="o", doc_id="a", stage_run_id=step, state="accepted", token="t", pages=3,
            page_price_inr=1, azure_model="m", submitted_at=datetime.now(UTC)))
        db.sync.flush()
    found = await StatusRepository(db).reports(["a", "z"])  # type: ignore[arg-type]
    [run], goes_on = found["a"].runs, accepted and why is not None
    assert run.batch is not None and run.batch.held is not goes_on
    assert found["z"].ahead == goes_on


async def test_only_a_report_of_the_batch_is_retried_from_it(db: Database) -> None:
    read_in_a_batch(db)
    db.batch("other")
    with pytest.raises(batches.NoSuchReport):
        await from_batch(db, batch_id="other")
    with pytest.raises(batches.NoSuchBatch):
        await from_batch(db, batch_id="none")


async def test_a_report_counts_once_in_its_batch(db: Database) -> None:
    """By how its last run there ended, also once it is deleted. Its costs add up."""
    db.batch("b", "running")
    for doc_id in "xyz":
        db.report(doc_id)
        for n, outcome in enumerate(("stopped", "with_gaps", "complete")[:"xyz".index(doc_id) + 1]):
            db.run(doc_id, f"{doc_id}{n}", at=n, outcome=outcome, cost_inr=2, batch_id="b",
                   batch_doc_id=doc_id)
    for run in await db.scalars(select(ProcessingRun).where(ProcessingRun.doc_id == "z")):
        run.doc_id = None
    db.sync.flush()
    totals = (await BatchRepository(db).totals(["b"]))["b"]  # type: ignore[arg-type]
    assert totals.outcomes == {"stopped": 1, "with_gaps": 1, "complete": 1}
    assert totals.spent_inr == 12


@pytest.mark.usefixtures("no_clock")
async def test_a_batch_s_page_costs_the_same_however_large_it_is(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of each Report whose Retry would read all its sections again, a file says how many
    there are. The page is asked for every few seconds, so their number has an end."""
    db.batch("b")
    names = [f"r{n:03}" for n in range(100)]
    for name in names:
        db.report(name)
        db.run(name, f"run-{name}", batch_id="b", batch_doc_id=name, outcome="stopped")
        db.step(name, "ocr", "done", 0, run=f"run-{name}")
        db.step(name, "ast", "done", 1, run=f"run-{name}")
        db.step(name, "semantic", run=f"run-{name}", at=2, **FAILED)

    size = 1

    async def reports(self: BatchRepository, batch_id: str) -> list[BatchReport]:
        """Its own SQL is Postgres' only: two queries for all of them."""
        return [BatchReport(f"run-{name}", name, name, "stopped", 1.0, Decimal(0), ())
                for name in names[:size]]

    monkeypatch.setattr(BatchRepository, "reports", reports)
    monkeypatch.setattr(batch_router, "get_settings", lambda: None)
    monkeypatch.setattr(batch_router.OcrSettings, "from_settings",
                        lambda _: SimpleNamespace(page_price_inr=Decimal(1)))
    sent: list[str] = []
    event.listen(db.sync.get_bind(), "before_cursor_execute",
                 lambda *args: sent.append(args[2]))

    async def shown(**page: int) -> tuple[list[str | None], int, int]:
        sent.clear()
        files = Files()
        detail = await batch_router.batch_detail(
            db, statuses(using(None), files), "b", **page)  # type: ignore[arg-type]
        assert all(r.processing and r.processing.can_retry for r in detail.reports)
        return [r.doc_id for r in detail.reports], len(sent), len(files.read)

    _, for_one, _ = await shown()
    size = 100
    first, queries, files = await shown()
    assert (first, files) == (names[:REPORTS_PER_PAGE], REPORTS_PER_PAGE)
    assert queries == for_one
    assert await shown(limit=3, offset=98) == (names[98:], for_one, 2)


async def test_an_old_report_is_retried_without_a_run_to_name(db: Database) -> None:
    db.report("a")
    db.step("a", "ocr", run=None, at=0, **FAILED)
    requested = await retry(db)
    run = await db.get(ProcessingRun, requested.run_id)
    assert run.retry_of is None and await queued(db) == ["ocr"]
