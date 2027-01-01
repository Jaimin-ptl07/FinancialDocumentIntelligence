"""What the failure scenarios conclude from the steps, the queue and the stores."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from tests.harness.processing import outcomes
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.outcomes import (
    SECTIONS,
    STEPS,
    AtRest,
    FaultNotInjected,
    attempts,
    finish,
    next_attempt_seconds,
    setting_up,
    stop,
    unreported_losses,
)
from tests.harness.processing.waiting import Queue, Snapshot

_EMPTY = Queue(0, 0)
_NOON = datetime(2027, 1, 1, 12, tzinfo=UTC)


def _step(name: str, status: str, error: str | None = None, **more: object) -> dict[str, object]:
    return {"doc_id": "doc", "stage_name": name, "status": status, "error": error, **more}


def _all_done() -> list[dict[str, object]]:
    return [_step(name, "done") for name in STEPS]


class _Stores:
    """The stored results and the projection of a Report that lost nothing."""

    def __init__(self, steps: Sequence[dict[str, object]]) -> None:
        self.runs = list(steps)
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
    monkeypatch.setattr(outcomes, "_REST_WHILE_RUNNING_SECONDS", 0.0, raising=False)


@pytest.fixture
def azure() -> FakeAzure:
    """Every question of one Report was asked and answered."""
    fake = FakeAzure()
    for n in range(SECTIONS):
        fake.labels.asked.append(str(n))
        fake.labels.answered.append(str(n))
    return fake


def _c(steps: Sequence[dict[str, object]], queue: Queue | None = _EMPTY) -> _Scripted:
    return _Scripted(Snapshot(steps, queue))


def test_an_upload_leads_to_every_step_but_ping() -> None:
    assert {"ocr", "semantic", "index", "fog_reason"} <= set(STEPS)
    assert "ping" not in STEPS


# --- finished, or not --------------------------------------------------------


async def test_a_report_is_finished_when_every_step_is_done(azure: FakeAzure) -> None:
    await finish(_c(_all_done()), azure, "doc", within=1)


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


async def test_an_open_step_without_a_message_is_never_run_today(azure: FakeAzure) -> None:
    with pytest.raises(AssertionError, match="came to rest unfinished: .*running: index"):
        await finish(_c([*_all_done(), _step("index", "running")]), azure, "doc", within=1)


async def test_an_open_step_of_a_processing_run_is_waited_for(azure: FakeAzure) -> None:
    step = _step("index", "running", processing_run_id="run", lease_token="t")
    with pytest.raises(TimeoutError, match="running: index"):
        await finish(_c([*_all_done(), step]), azure, "doc", within=1)


async def test_the_columns_of_e2_alone_do_not_make_a_step_wait(azure: FakeAzure) -> None:
    step = _step("index", "running", processing_run_id=None, lease_token=None)
    with pytest.raises(AssertionError, match="came to rest unfinished"):
        await finish(_c([*_all_done(), step]), azure, "doc", within=1)


class _Clock:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        monkeypatch.setattr(outcomes, "_REST_SECONDS", 10.0)
        monkeypatch.setattr(outcomes, "_REST_WHILE_RUNNING_SECONDS", 45.0, raising=False)
        monkeypatch.setattr(outcomes.time, "monotonic", lambda: self.now)


def test_a_step_may_still_run_though_its_message_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """After a lost connection RabbitMQ delivers the message again; the copy finds the
    step in progress and ends, and the first worker goes on without a message."""
    clock, at_rest = _Clock(monkeypatch), AtRest(["doc"])
    running = Snapshot([_step("semantic", "running", id="1")], _EMPTY)
    assert not at_rest(running)
    clock.now = 44
    assert not at_rest(running)
    clock.now = 45
    assert at_rest(running)


def test_a_step_that_ends_starts_the_quiet_time_again(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, at_rest = _Clock(monkeypatch), AtRest(["doc"])
    at_rest(Snapshot([_step("semantic", "running", id="1")], _EMPTY))
    done = Snapshot([_step("semantic", "done", id="1")], _EMPTY)
    clock.now = 30
    assert not at_rest(done)  # the steps after it are about to be sent
    clock.now = 39
    assert not at_rest(done)
    clock.now = 40
    assert at_rest(done)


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


# --- stopped, and attempts ---------------------------------------------------


async def test_a_stop_needs_a_reason() -> None:
    assert (await stop(_c([_step("ocr", "failed", "refused")]), "doc", "ocr", within=1)
            )["error"] == "refused"
    with pytest.raises(AssertionError, match="does not say why"):
        await stop(_c([_step("ocr", "failed")]), "doc", "ocr", within=1)
    with pytest.raises(AssertionError, match="did not stop"):
        await stop(_c([_step("ocr", "done")]), "doc", "ocr", within=1)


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
