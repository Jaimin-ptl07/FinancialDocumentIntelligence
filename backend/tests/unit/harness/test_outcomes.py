"""What the failure scenarios conclude from the steps, the queue and the stores."""

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from fdi.modules.documents.models import ProcessingRun
from tests.harness.processing import outcomes
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.outcomes import (
    SECTIONS,
    STEPS,
    AtRest,
    FaultNotInjected,
    assert_clean,
    attempts,
    finish,
    next_attempt_seconds,
    setting_up,
    stop,
    unreported_losses,
)
from tests.harness.processing.stores import Stores
from tests.harness.processing.waiting import Queue, Snapshot

_EMPTY = Queue(0, 0)
_NOON = datetime(2027, 1, 1, 12, tzinfo=UTC)


def _step(name: str, status: str, error: str | None = None, **more: object) -> dict[str, object]:
    return {"id": name, "doc_id": "doc", "stage_name": name, "status": status,
            "error": error, **more}


def _all_done() -> list[dict[str, object]]:
    return [_step(name, "done") for name in STEPS]


class _Stores:
    """The stored results and the projection of a Report that lost nothing."""

    def __init__(self, steps: Sequence[dict[str, object]]) -> None:
        self.runs = list(steps)
        self.open = 0
        self.outcome = "complete"
        self.chunks: set[str] = set()
        self.projection: dict[str, object] | None = {
            "status": "projected", "observation_count": 38, "reason": ""}
        self.results: dict[str, object] = {
            "semantic": {"failed_sections": 0},
            "fog_mapping": {"bases": {"consolidated": {"unmapped": [
                {"label": "Tax", "reason": "model_said_unmapped"}]}}}}

    async def steps(self, doc_id: str) -> list[dict[str, object]]:
        return self.runs

    async def rows(self, sql: str, *arguments: object) -> list[dict[str, object]]:
        return [] if self.projection is None else [self.projection]

    async def queue(self) -> Queue:
        return _EMPTY

    async def open_runs(self, doc_id: str) -> int:
        return self.open

    async def run_outcome(self, doc_id: str) -> str:
        return self.outcome

    async def duplicates(self, table: str, doc_id: str) -> int:
        return 0

    async def chunk_ids(self, doc_id: str) -> set[str]:
        return self.chunks

    async def result(self, doc_id: str, step: str) -> object:
        return self.results.get(step)


class _Scripted:
    """Shows one snapshot for ever."""

    def __init__(self, snapshot: Snapshot) -> None:
        self._snapshot = snapshot
        self.stores = _Stores(snapshot.steps)

    async def logs(self) -> str:
        return "--- worker 0"

    async def until(self, predicate, timeout_s: float) -> float:
        for _ in range(20):
            if predicate(self._snapshot):
                return 0.0
        raise TimeoutError("not reached")


@pytest.fixture(autouse=True)
def _at_rest_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outcomes, "_REST_SECONDS", 0.0)
    monkeypatch.setattr(outcomes, "_SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(outcomes, "_SETTLE_TIMEOUT", 0.3)


@pytest.fixture
def azure() -> FakeAzure:
    """Every question of one Report was asked and answered."""
    fake = FakeAzure()
    for n in range(SECTIONS):
        fake.labels.asked.append(str(n))
        fake.labels.answered.append(str(n))
    return fake


def _c(steps: Sequence[dict[str, object]], queue: Queue | None = _EMPTY, *,
       open_runs: Sequence[str] = ()) -> _Scripted:
    return _Scripted(Snapshot(steps, queue, frozenset(open_runs)))


def test_an_upload_leads_to_every_step_but_ping() -> None:
    assert {"ocr", "semantic", "index", "fog_reason"} <= set(STEPS)
    assert "ping" not in STEPS


# --- finished, or not --------------------------------------------------------


async def test_a_report_is_finished_when_every_step_is_done(azure: FakeAzure) -> None:
    await finish(_c(_all_done()), azure, "doc", within=1)


@pytest.mark.parametrize("outcome", ["stopped", "with_gaps"])
async def test_a_report_whose_run_did_not_complete_is_not_whole(
    azure: FakeAzure, outcome: str
) -> None:
    c = _c(_all_done())
    c.stores.outcome = outcome
    with pytest.raises(AssertionError, match=f"ended as {outcome}"):
        await finish(c, azure, "doc", within=1)


async def test_work_left_in_the_queue_is_not_the_end(azure: FakeAzure) -> None:
    with pytest.raises(TimeoutError, match="not finished"):
        await finish(_c(_all_done(), Queue(1, 0)), azure, "doc", within=1)


async def test_an_unknown_queue_is_not_an_empty_one(azure: FakeAzure) -> None:
    with pytest.raises(TimeoutError):
        await finish(_c(_all_done(), None), azure, "doc", within=1)


async def test_a_report_nobody_works_on_any_more_has_not_finished(azure: FakeAzure) -> None:
    steps = [s for s in _all_done() if s["stage_name"] not in ("index", "embedding")]
    with pytest.raises(AssertionError, match="never started: .*index"):
        await finish(_c([*steps, _step("embedding", "failed")]), azure, "doc", within=1)


@pytest.mark.parametrize("status", ["queued", "running"])
async def test_an_open_step_is_waited_for_though_the_queue_is_empty(
    azure: FakeAzure, status: str
) -> None:
    """Its message may be lost, or it may wait for a retry: the relay sends it again."""
    with pytest.raises(TimeoutError, match=f"{status}: index"):
        await finish(_c([*_all_done(), _step("index", status)]), azure, "doc", within=1)


async def test_an_open_run_is_waited_for_though_no_step_is_open(azure: FakeAzure) -> None:
    """The repair check queues what it still owes, or closes it."""
    steps = [s for s in _all_done() if s["stage_name"] != "index"]
    with pytest.raises(TimeoutError, match="its Processing run is open"):
        await finish(_c(steps, open_runs=["doc"]), azure, "doc", within=1)
    with pytest.raises(TimeoutError, match="its Processing run is open"):
        await finish(_c(_all_done(), open_runs=["doc"]), azure, "doc", within=1)


async def test_the_open_run_of_another_report_does_not_count(azure: FakeAzure) -> None:
    await finish(_c(_all_done(), open_runs=["another"]), azure, "doc", within=1)


def test_a_step_that_ends_starts_the_quiet_time_again(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    monkeypatch.setattr(outcomes, "_REST_SECONDS", 10.0)
    monkeypatch.setattr(outcomes.time, "monotonic", lambda: now)
    at_rest = AtRest(["doc"])
    assert not at_rest(Snapshot([_step("semantic", "running", id="1")], _EMPTY))
    now = 30
    failed = Snapshot([_step("semantic", "failed", id="1")], _EMPTY)
    assert not at_rest(failed)
    now = 39
    assert not at_rest(failed)
    now = 40
    assert at_rest(failed)


async def test_the_latest_run_of_a_step_counts(azure: FakeAzure) -> None:
    await finish(_c([_step("ocr", "failed"), *_all_done()]), azure, "doc", within=1)


# --- finished, but not whole -------------------------------------------------


@pytest.mark.parametrize("projection", [
    None,
    {"status": "skipped", "observation_count": 0, "reason": "not filed"},
    {"status": "projected", "observation_count": 0, "reason": ""},
])
async def test_a_report_without_facts_has_not_recovered(azure: FakeAzure, projection) -> None:
    c = _c(_all_done())
    c.stores.projection = projection
    with pytest.raises(AssertionError, match="no Financial facts"):
        await finish(c, azure, "doc", within=1)


@pytest.mark.parametrize(("step", "result"), [
    ("semantic", {"failed_sections": 1}),
    ("fog_mapping", {"bases": {"standalone": {"unmapped": [
        {"label": "Tax", "reason": "model_call_failed"}]}}}),
])
async def test_a_failed_call_stored_as_an_answer_is_a_loss(
    azure: FakeAzure, step: str, result: object
) -> None:
    c = _c(_all_done())
    c.stores.results[step] = result
    with pytest.raises(AssertionError, match=f"{step}: 1"):
        await finish(c, azure, "doc", within=1)
    assert await unreported_losses(c, "doc") == {step: 1}

    c.stores.runs = [s | {"gaps": ["Tax"]} if s["stage_name"] == step else s
                     for s in c.stores.runs]
    assert await unreported_losses(c, "doc") == {}


async def test_a_step_that_failed_reports_its_loss_itself() -> None:
    c = _c([_step("fog_mapping", "failed")])
    assert await unreported_losses(c, "doc") == {}


async def test_a_question_never_answered_is_a_loss(azure: FakeAzure) -> None:
    azure.mappings.asked.append("a mapping")
    with pytest.raises(AssertionError, match="1 question"):
        await finish(_c(_all_done()), azure, "doc", within=1)


async def test_a_section_never_asked_about_is_a_loss(azure: FakeAzure) -> None:
    azure.labels.asked.pop()
    azure.labels.answered.pop()
    with pytest.raises(AssertionError, match=f"{SECTIONS - 1} of {SECTIONS} sections"):
        await finish(_c(_all_done()), azure, "doc", within=1)


async def test_the_latest_run_is_read_by_columns_that_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stores are faked here, so nothing else would notice before a scenario runs."""
    asked: list[str] = []

    async def rows(self: Stores, sql: str, *arguments: object) -> list[dict[str, object]]:
        asked.append(sql)
        return [{"outcome": "complete"}]

    monkeypatch.setattr(Stores, "rows", rows)
    assert await Stores.run_outcome(Stores.__new__(Stores), "doc") == "complete"
    named = set(re.findall(r"(?:SELECT|WHERE|BY) (\w+)", asked[0]))
    assert named <= set(ProcessingRun.__table__.columns.keys())


# --- clean afterwards --------------------------------------------------------


async def test_a_run_left_open_is_not_clean(azure: FakeAzure) -> None:
    c = _c(_all_done())
    await assert_clean(c, azure, "doc")
    c.stores.open = 1
    with pytest.raises(AssertionError, match="Processing run is still open"):
        await assert_clean(c, azure, "doc")


@pytest.mark.parametrize("status", ["queued", "running"])
async def test_a_step_left_open_is_not_clean(azure: FakeAzure, status: str) -> None:
    with pytest.raises(AssertionError, match=f"index: {status}"):
        await assert_clean(_c([_step("index", status)]), azure, "doc")


async def test_search_entries_are_the_chunks_or_none_if_index_never_ended(
    azure: FakeAzure,
) -> None:
    c = _c(_all_done())
    c.stores.chunks = {"1", "2"}
    with pytest.raises(AssertionError, match="0 stored, 2 chunks"):
        await assert_clean(c, azure, "doc")
    await assert_clean(c, azure, "doc", indexed=False)
    azure.vectors = {"doc:1": {}}
    with pytest.raises(AssertionError, match="1 stored"):
        await assert_clean(c, azure, "doc", indexed=False)


# --- stopped, and attempts ---------------------------------------------------


def _stopped(steps: Sequence[dict[str, object]]) -> _Scripted:
    c = _c(steps)
    c.stores.outcome = "stopped"
    return c


async def test_a_stop_needs_a_reason() -> None:
    assert (await stop(_stopped([_step("ocr", "failed", "refused")]), "doc", "ocr", within=1)
            )["error"] == "refused"
    with pytest.raises(AssertionError, match="does not say why"):
        await stop(_c([_step("ocr", "failed")]), "doc", "ocr", within=1)
    with pytest.raises(AssertionError, match="did not stop"):
        await stop(_c([_step("ocr", "done")]), "doc", "ocr", within=1)


async def test_a_step_that_stops_keeps_back_only_what_needs_it() -> None:
    steps = [_step("index", "failed", "refused") if s["stage_name"] == "index" else s
             for s in _all_done()]
    await stop(_stopped(steps), "doc", "index", within=1)
    lost = [s for s in steps if s["stage_name"] != "fog_reason"]
    with pytest.raises(AssertionError, match="do not need index.*fog_reason"):
        await stop(_stopped(lost), "doc", "index", within=1)
    with pytest.raises(AssertionError, match="ended as complete"):
        await stop(_c(steps), "doc", "index", within=1)


async def test_a_stopped_step_may_leave_a_report_of_use() -> None:
    steps = [_step("index", "failed", "refused") if s["stage_name"] == "index" else s
             for s in _all_done()]
    c = _c(steps)
    c.stores.outcome = "with_gaps"
    await stop(c, "doc", "index", within=1, outcome="with_gaps")
    with pytest.raises(AssertionError, match="ended as with_gaps, not stopped"):
        await stop(c, "doc", "index", within=1)


async def test_waiting_for_a_stop_ends_at_one_attempt_too_many() -> None:
    steps = [_step("index", "running")] * 4
    with pytest.raises(AssertionError, match="4 attempts"):
        await stop(_c(steps, Queue(0, 1)), "doc", "index", within=1, at_most=3)


def test_attempts_are_numbered_or_else_counted() -> None:
    assert attempts([_step("index", "failed")] * 3) == 3
    assert attempts([_step("index", "failed", attempt=1)] * 3) == 3
    numbered = [_step("index", "failed", attempt=n) for n in (1, 2, 1, 2)]
    assert attempts(numbered) == 2


@pytest.mark.parametrize(("more", "seconds"), [
    ({}, 5.0),
    ({"started_at": _NOON + timedelta(seconds=9)}, 9.0),
    ({"started_at": None}, None),  # queued, but nobody has begun
])
async def test_the_next_attempt_begins_when_a_worker_takes_it(more, seconds) -> None:
    run = _step("ocr", "running", created_at=_NOON + timedelta(seconds=5), **more)
    assert await next_attempt_seconds(_c([run]), "doc", "ocr", _NOON) == seconds


@pytest.mark.parametrize("error", [AssertionError("x"), TimeoutError("x")])
def test_what_goes_wrong_before_the_fault_is_not_the_expected_failure(error: Exception) -> None:
    with pytest.raises(FaultNotInjected) as raised, setting_up():
        raise error
    assert not isinstance(raised.value, AssertionError | TimeoutError)
