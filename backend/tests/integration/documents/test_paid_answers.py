"""The answers of `semantic`, on Postgres and MinIO (E2 spec §6.1): each is saved with its
cost as it arrives, none is paid for twice, and what fails is tried again or named.

The rules are also covered without a database, in tests/unit/documents/test_paid_calls.py,
test_lost_results.py and test_semantic_stage_failures.py."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy
from sqlalchemy import func, select

from fdi.infrastructure.db.bounded import BoundedTransactions
from fdi.infrastructure.db.engine import make_engine
from fdi.modules.documents import DocumentRepository, StageContext, sweep_lost_steps
from fdi.modules.documents.domain.semantic import CHECK_HEADING, CLASSIFY_PROMPT, ClassifyResult
from fdi.modules.documents.models import PaidAnswer, ProcessingRun, ServiceHealth, StageRun
from fdi.modules.documents.pipeline.failures import BreakerRules, RetryRules, Service
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.repositories.health import HealthRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.stages.semantic import SemanticStage
from fdi.modules.jobs import LeaseThread
from fdi.modules.llmops import PinnedVersions
from fdi.modules.usage.models import LlmUsageEvent
from fdi.shared.llm.call import Prompt
from fdi.shared.llm.pricing import LlmCallUsage
from tests.integration.documents.test_dispatching import ago
from tests.integration.documents.test_leased_steps import Stage, proxied
from tests.integration.documents.test_step_retries import (  # noqa: F401
    Processed,
    _nothing_left_open,
)
from tests.unit.documents.test_failures import from_openai, given_up

pytestmark = pytest.mark.integration

NO_BREAKERS = RetryRules(breakers=BreakerRules(enabled=False))
COST = Decimal("0.3325")  # of one call: (1000 * 2.5 + 100 * 10) / 1e6 USD, at 95 INR


class Killed(BaseException):
    """The worker is gone: no handler runs, and nothing is recorded."""


class Labels:
    """A `SemanticClient`. `before` runs in each call, and may raise."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.before: Callable[[str], None] = lambda heading: None
        self.labels: dict[str, str] = {}  # other than "NOTES"

    def classify(self, heading: str, text: str, *, meta: object, system: str) -> ClassifyResult:
        self.asked.append(heading)
        self.before(heading)
        return ClassifyResult(self.labels.get(heading, "NOTES"), LlmCallUsage(
            model="gpt-4o", input_tokens=1000, output_tokens=100, duration_ms=5))


class Ast(Stage):
    sections = 5

    async def run(self, ctx: StageContext) -> object:
        self.calls += 1
        return {"sections": [{"heading": f"S{n}", "paragraphs": [f"text {n}"]}
                             for n in range(self.sections)]}


class Labelled(Processed):
    """ast -> semantic -> chunks(ast, semantic), where `semantic` is the real one."""

    def __init__(self, session_factory: Any, store: Any, database_url: str) -> None:
        super().__init__(session_factory, store, database_url)
        self.ast, self.client = Ast("ast"), Labels()
        self.stages = {"ast": self.ast, "chunks": Stage("chunks", "ast", "semantic")}
        self.registry = StageRegistry()
        for stage in (self.ast, SemanticStage(), self.stages["chunks"]):
            self.registry.register(stage)
        self.resolver = DagResolver(self.registry.all())
        self.services: dict[str, object] = {"semantic": self.client}

    async def deliver(self, stage: str, *, lease_seconds: int = 120,  # type: ignore[override]
                      database_url: str | None = None,
                      rules: RetryRules = NO_BREAKERS) -> tuple[str, ...]:
        step = (await self.steps(stage))[-1]
        return await asyncio.wait_for(run_step(
            step.id, session_factory=self.sf, store=self.store, registry=self.registry,
            resolver=self.resolver, services=self.services,
            database_url=database_url or self.database_url, lease_seconds=lease_seconds,
            rules=rules,
        ), timeout=90)

    async def label(self, **options: Any) -> StageRun:
        """Deliver `semantic`, which is due or waits for a retry; the step as it ended."""
        await self.retry_now("semantic")
        step_id = (await self.steps("semantic"))[-1].id
        await self.deliver("semantic", **options)
        return next(s for s in await self.steps("semantic") if s.id == step_id)

    async def answers(self) -> list[PaidAnswer]:
        async with self.sf() as s:
            return list(await s.scalars(select(PaidAnswer).where(PaidAnswer.doc_id == self.id)
                                        .order_by(PaidAnswer.created_at)))

    async def charged(self) -> tuple[Counter[str | None], Decimal]:
        """The usage records, by attempt, and the cost of the Processing runs."""
        async with self.sf() as s:
            by_step = Counter(await s.scalars(
                select(LlmUsageEvent.stage_run_id)
                .join(StageRun, StageRun.id == LlmUsageEvent.stage_run_id)
                .where(LlmUsageEvent.doc_id == self.id, LlmUsageEvent.status == "ok",
                       StageRun.stage_name == "semantic")))
            cost = await s.scalar(select(func.sum(ProcessingRun.cost_inr))
                                  .where(ProcessingRun.doc_id == self.id))
        return by_step, cost or Decimal(0)

    async def lose_worker_now(self) -> None:
        """Its heartbeat stops, and the sweep finds it."""
        await self.set_step("semantic", heartbeat_at=ago(121))
        async with self.sf() as s:
            assert await sweep_lost_steps(s, 120, resolver=self.resolver) == 1
            await s.commit()

    def from_another_process(self, statement: str) -> None:
        """Run it while this loop is blocked by a call, on a connection of its own. `:doc` in
        it is the Report."""
        async def execute() -> None:
            engine = make_engine(self.database_url)
            try:
                async with engine.begin() as conn:
                    await conn.execute(sqlalchemy.text(statement),
                                       {"doc": self.id} if ":doc" in statement else {})
            finally:
                await engine.dispose()

        with ThreadPoolExecutor(1) as thread:
            thread.submit(asyncio.run, execute()).result(30)


@pytest.fixture
async def report(
    request: pytest.FixtureRequest, session_factory: Any, store: Any, postgres_url: str
) -> Labelled:
    """`semantic` is due. A parameter is the number of its sections, else 5."""
    report = Labelled(session_factory, store, postgres_url)
    report.ast.sections = getattr(request, "param", 5)
    await report.create()
    await report.request("ast")
    await report.deliver("ast")
    return report


@pytest.fixture(autouse=True)
async def _every_service_is_there(session_factory: Any) -> AsyncIterator[None]:
    """Every test of the database shares these rows."""
    async def clean() -> None:
        async with session_factory() as s:
            await s.execute(sqlalchemy.delete(ServiceHealth))
            await s.commit()

    await clean()
    yield
    await clean()


def at(heading: str, do: Callable[[], None]) -> Callable[[str], None]:
    def before(asked: str) -> None:
        if asked == heading:
            do()
    return before


def raising(exc: BaseException) -> Callable[[], None]:
    def fail() -> None:
        raise exc
    return fail


# --- saving -------------------------------------------------------------------------------


async def test_an_answer_and_its_cost_commit_together(report: Labelled) -> None:
    """Seen from another connection while the third call is made."""
    seen: list[int] = []
    look = ("DO $$ BEGIN "
            f"IF (SELECT count(*) FROM paid_answer a WHERE a.doc_id = '{report.id}') <> 2 "
            "OR (SELECT count(*) FROM llm_usage_event e JOIN stage_run r ON r.id = e.stage_run_id "
            f"WHERE e.doc_id = '{report.id}' AND r.stage_name = 'semantic') <> 2 "
            f"OR (SELECT cost_inr FROM processing_run WHERE doc_id = '{report.id}') <> 0.6650 "
            "THEN RAISE EXCEPTION 'not saved yet'; END IF; END $$")

    def check() -> None:
        report.from_another_process(look)
        seen.append(1)

    report.client.before = at("S2", check)
    step = await report.label()
    assert seen == [1] and step.status == "done" and step.gaps is None
    assert [a.answer for a in await report.answers()] == [{"label": "NOTES"}] * 5
    assert await report.charged() == ({step.id: 5}, 5 * COST)


async def test_an_error_while_saving_leaves_neither(
    report: Labelled, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: object, run_id: str, inr: Decimal) -> None:
        raise RuntimeError("before the commit")

    monkeypatch.setattr(StepRepository, "add_cost", broken)
    step = await report.label()
    assert (step.status, step.error_kind) == ("failed", "code_error")
    assert report.client.asked == ["S0"], "it is no fault of the section"
    assert await report.answers() == [] and await report.charged() == ({}, 0)


async def test_an_answer_is_saved_after_a_short_outage(
    report: Labelled, postgres_url: str
) -> None:
    with proxied(postgres_url) as (proxy, url, proxy_loop):
        async def up_again() -> None:
            await asyncio.sleep(4)
            await proxy.up()

        def cut() -> None:
            proxy.down_from_thread()
            asyncio.run_coroutine_threadsafe(up_again(), proxy_loop)

        report.client.before = at("S2", cut)
        step = await report.label(database_url=url, lease_seconds=40)
    assert step.status == "done" and len(report.client.asked) == 5
    assert await report.charged() == ({step.id: 5}, 5 * COST)


async def test_what_is_saved_is_not_in_an_error(postgres_url: str) -> None:
    """Errors are logged and stored with the step."""
    transactions = BoundedTransactions(postgres_url)
    try:
        with pytest.raises(sqlalchemy.exc.DBAPIError) as raised:
            await transactions.run(lambda s: s.execute(
                sqlalchemy.text("SELECT CAST(:answer AS text), 1 / (random() * 0)::int"),
                {"answer": "text of the Report"}), seconds=30)
    finally:
        await transactions.close()
    assert "text of the Report" not in str(raised.value) + repr(raised.value)


async def test_answers_go_with_their_report(report: Labelled) -> None:
    await report.label()
    run = await report.run()
    async with report.sf() as s:
        await DocumentRepository(s).delete(report.id)
        await s.commit()
    assert await report.answers() == []
    async with report.sf() as s:
        kept = await s.get(ProcessingRun, run.id)
    assert kept is not None and kept.cost_inr == 5 * COST


# --- a worker that is lost -----------------------------------------------------------------


async def test_a_killed_semantic_step_repeats_at_most_one_call(report: Labelled) -> None:
    report.client.before = at("S3", raising(Killed()))
    with pytest.raises(Killed):
        await report.label()
    assert len(await report.answers()) == 3
    await report.lose_worker_now()

    report.client.before = lambda heading: None
    step = await report.label()
    assert step.status == "done"
    assert report.client.asked == ["S0", "S1", "S2", "S3", "S3", "S4"]
    by_step, cost = await report.charged()
    assert by_step == {(await report.steps("semantic"))[0].id: 3, step.id: 2}
    assert cost == 5 * COST


async def test_a_reply_that_is_no_label_is_not_paid_for_again(report: Labelled) -> None:
    report.client.labels = {"S0": "no label"}
    report.client.before = at("S3", raising(Killed()))
    with pytest.raises(Killed):
        await report.label()
    await report.lose_worker_now()
    report.client.before = lambda heading: None
    step = await report.label()
    assert step.status == "done"
    assert step.gaps == {"sections": ["S0"], "invalid_answers": 1}, "a Retry cannot fill it"
    assert report.client.asked == ["S0", "S1", "S2", "S3", "S3", "S4"]
    assert (await report.charged())[1] == 5 * COST


async def test_a_step_that_gets_further_each_time_is_not_stopped(report: Labelled) -> None:
    """Deploys in a row. Without a new answer three lost workers are the end."""
    for killed_at in ("S1", "S2", "S3", "S4"):
        report.client.before = at(killed_at, raising(Killed()))
        with pytest.raises(Killed):
            await report.label()
        await report.lose_worker_now()
    assert [s.attempt for s in await report.steps("semantic")] == [1, 1, 1, 1, 1]
    for _ in range(3):
        with pytest.raises(Killed):
            await report.label()
        await report.lose_worker_now()
    steps = await report.steps("semantic")
    assert [s.attempt for s in steps] == [1, 1, 1, 1, 1, 2, 3]
    assert {s.error_kind for s in steps} == {"worker_lost"}
    assert await report.outcome() == "stopped"


async def test_a_worker_that_lost_its_lease_saves_no_answer(report: Labelled) -> None:
    report.client.before = at("S2", lambda: report.from_another_process(
        "UPDATE stage_run SET lease_token = 'another worker' "
        "WHERE doc_id = :doc AND stage_name = 'semantic'"))
    step = await report.label()
    assert (step.status, step.lease_token) == ("running", "another worker")
    assert report.client.asked == ["S0", "S1", "S2"], "and it asks for nothing more"
    assert len(await report.answers()) == 2
    assert await report.charged() == ({step.id: 2}, 2 * COST)


async def test_no_call_starts_once_the_lease_is_unsafe(
    report: Labelled, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer of the call that was running is kept: its row is still this worker's."""
    report.client.before = at("S2", lambda: monkeypatch.setattr(
        LeaseThread, "safe", lambda self: False))
    step = await report.label()
    assert step.status == "running" and report.client.asked == ["S0", "S1", "S2"]
    assert len(await report.answers()) == 3
    assert await report.charged() == ({step.id: 3}, 3 * COST)


# --- what is asked again -------------------------------------------------------------------


async def make_again(report: Labelled) -> StageRun:
    """Somebody asks for `semantic`, whose stored result has gone, in a run of its own."""
    await report.finish_all()
    await report.lose("semantic")
    await report.request("semantic")
    return await report.label()


async def test_a_replay_uses_the_saved_answers(report: Labelled) -> None:
    first = await report.label()
    again = await make_again(report)
    assert again.output_hash == first.output_hash and len(report.client.asked) == 5
    assert await report.charged() == ({first.id: 5}, 5 * COST)


async def test_a_new_prompt_version_is_asked_again(report: Labelled) -> None:
    await report.label()
    newer = Prompt(CLASSIFY_PROMPT.name, 2, "another prompt")

    class Registry:
        async def pin(self) -> PinnedVersions:
            return PinnedVersions({newer.name: newer}, {}, frozenset({newer.name}))

    await report.finish_all()
    report.services["llm_registry"] = Registry()
    await report.request("semantic")
    step = await report.label()
    assert step.status == "done" and report.client.asked == [f"S{n}" for n in range(5)] * 2
    assert len(await report.answers()) == 10, "the earlier ones stay"


async def test_an_answer_that_cannot_be_read_is_asked_again(report: Labelled) -> None:
    await report.label()
    old = (await report.answers())[1]
    async with report.sf() as s:
        await s.execute(sqlalchemy.update(PaidAnswer).where(PaidAnswer.id == old.id)
                        .values(answer=["another format"]))
        await s.commit()
    step = await make_again(report)
    assert step.status == "done" and report.client.asked[5:] == ["S1"]
    new = next(a for a in await report.answers() if a.request_hash == old.request_hash)
    assert new.answer == {"label": "NOTES"} and new.id != old.id
    assert new.created_at == old.created_at, "the step has not got further by it"
    assert (await report.charged())[1] == 6 * COST


# --- what fails ------------------------------------------------------------------------------


async def test_a_content_filter_refusal_becomes_a_named_gap(report: Labelled) -> None:
    report.client.before = at("S1", raising(from_openai(400)))
    step = await report.label()
    assert step.status == "done" and step.gaps == {"sections": ["S1"]}
    body: Mapping[str, Any] = await report.store.get_json(step.artifact_key)
    assert [s["type"] for s in body["sections"]] == ["NOTES", "OTHER", "NOTES", "NOTES", "NOTES"]
    await report.deliver("chunks")
    assert (await report.run()).gaps is not None
    assert (await report.run()).gaps["semantic"] == {"sections": ["S1"]}  # type: ignore[index]


async def test_a_failure_that_passes_leaves_no_gap(report: Labelled) -> None:
    report.client.before = at("S1", raising(given_up("timeout")))
    first = await report.label()
    assert (first.status, first.error_kind) == ("failed", "unavailable")
    report.client.before = lambda heading: None
    second = await report.label()
    assert second.status == "done" and second.gaps is None
    assert report.client.asked[5:] == ["S1"], "only what failed"


@pytest.mark.parametrize("report", [100], indirect=True)  # which would bear 5 failures
async def test_an_outage_never_becomes_a_gap(report: Labelled) -> None:
    """Three temporary failures in a row stop an attempt, and the last one too."""
    def down(heading: str) -> None:
        raise given_up("timeout")

    report.client.before = down
    for attempt in range(1, 6):
        step = await report.label()
        assert (step.attempt, step.status, step.error_kind) == (attempt, "failed", "unavailable")
        assert len(report.client.asked) == 3 * attempt
    assert len(await report.steps("semantic")) == 5
    assert await report.answers() == []
    assert await report.outcome() == "stopped"


async def test_one_call_still_failing_on_the_final_attempt_is_a_gap(report: Labelled) -> None:
    report.client.before = at("S1", raising(given_up("timeout")))
    for _ in range(4):
        assert (await report.label()).error_kind == "unavailable"
    step = await report.label()
    assert (step.attempt, step.status, step.gaps) == (5, "done", {"sections": ["S1"]})
    assert report.client.asked[5:] == ["S1"] * 4


async def test_an_outage_in_the_last_attempt_is_waited_out(
    report: Labelled, session_factory: Any
) -> None:
    """Only S1 is left, and the other answers are saved: nothing else would tell it from a
    section that keeps failing."""
    async def others(*, failures: int) -> None:
        """Another Report's step was done, and then so many failed."""
        async with session_factory() as s:
            await s.execute(sqlalchemy.delete(ServiceHealth))
            for _ in range(failures):
                await HealthRepository(s, BreakerRules()).failed(
                    Service.AZURE_OPENAI, retry_after=None, error="x")
            await s.commit()

    report.client.before = at("S1", raising(given_up("timeout")))
    for attempt in range(1, 5):
        await others(failures=0)
        step = await report.label(rules=RetryRules())
        assert (step.attempt, step.error_kind) == (attempt, "unavailable")
    assert report.client.asked[5:] == ["S1", CHECK_HEADING] * 3, "the others answered first"
    assert len(await report.answers()) == 4
    by_step, cost = await report.charged()
    assert sorted(by_step.values()) == [1, 1, 1, 4] and cost == 7 * COST

    await others(failures=2)
    report.client.before = lambda heading: raising(given_up("timeout"))()
    step = await report.label(rules=RetryRules())
    assert (step.attempt, step.status, step.gaps) == (5, "failed", None)
    again = (await report.steps("semantic"))[-1]
    assert (again.attempt, again.status) == (5, "queued"), "the attempt is not used up"

    await others(failures=0)
    report.client.before = lambda heading: None
    step = await report.label(rules=RetryRules())
    assert (step.attempt, step.status, step.gaps) == (5, "done", None)


async def test_more_than_five_percent_failed_stops_semantic(report: Labelled) -> None:
    def refuse(heading: str) -> None:
        if heading in ("S1", "S3"):  # of 5, which bear 1
            raise from_openai(400)

    report.client.before = refuse
    step = await report.label()
    assert (step.status, step.error_kind) == ("failed", "refused")
    assert len(await report.steps("semantic")) == 1, "not tried again"
    assert len(await report.answers()) == 2, "what was paid for is kept"
    assert await report.outcome() == "stopped"


# --- a result that has gone ------------------------------------------------------------------


async def test_a_lost_result_is_made_again_from_the_answers(report: Labelled) -> None:
    await report.finish_all()
    await report.lose("semantic")
    await report.lose("chunks")
    await report.request("chunks")
    await report.finish_all()
    assert await report.ends("semantic") == ["done", "done"]
    assert len(report.client.asked) == 5 and (await report.charged())[1] == 5 * COST
    assert await report.outcome() == "complete"


@pytest.mark.parametrize("left", [0, 4])
async def test_a_lost_result_without_all_its_answers_stops(report: Labelled, left: int) -> None:
    """With none it is a Report from before answers were saved."""
    await report.finish_all()
    gone = [a.id for a in (await report.answers())[left:]]
    async with report.sf() as s:
        await s.execute(sqlalchemy.delete(PaidAnswer).where(PaidAnswer.id.in_(gone)))
        await s.commit()
    await report.lose("semantic")
    await report.lose("chunks")
    await report.request("chunks")
    await report.finish_all()
    assert await report.ends("semantic") == ["done"]
    assert await report.ends("chunks") == ["done", "missing_input"]
    assert len(report.client.asked) == 5
