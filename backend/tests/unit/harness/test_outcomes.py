"""What the failure scenarios conclude from the steps and the queue."""

from collections.abc import Sequence

import pytest

from tests.harness.processing import outcomes
from tests.harness.processing.outcomes import STEPS, FaultNotInjected, finish, setting_up, stop
from tests.harness.processing.waiting import Queue, Snapshot

_EMPTY = Queue(0, 0)


def _step(name: str, status: str, error: str | None = None) -> dict[str, object]:
    return {"doc_id": "doc", "stage_name": name, "status": status, "error": error}


def _all_done() -> list[dict[str, object]]:
    return [_step(name, "done") for name in STEPS]


class _Scripted:
    """Shows one snapshot after another, and the last one for ever."""

    stores = None

    def __init__(self, *snapshots: Snapshot) -> None:
        self._snapshots = list(snapshots)

    async def logs(self) -> str:
        return "--- worker 0"

    async def until(self, predicate, timeout_s: float) -> float:
        for snapshot in self._snapshots + self._snapshots[-1:] * 20:
            if predicate(snapshot):
                return 0.0
        raise TimeoutError("not reached")


@pytest.fixture(autouse=True)
def _at_rest_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outcomes, "_REST_SECONDS", 0.0)


def _c(steps: Sequence[dict[str, object]], queue: Queue | None = _EMPTY) -> _Scripted:
    return _Scripted(Snapshot(steps, queue))


def test_an_upload_leads_to_every_step_but_ping() -> None:
    assert {"ocr", "semantic", "index", "fog_reason"} <= set(STEPS)
    assert "ping" not in STEPS


async def test_a_report_is_finished_when_every_step_is_done() -> None:
    await finish(_c(_all_done()), "doc", within=1)


async def test_work_left_in_the_queue_is_not_the_end() -> None:
    with pytest.raises(TimeoutError, match="not finished"):
        await finish(_c(_all_done(), Queue(1, 0)), "doc", within=1)


async def test_an_unknown_queue_is_not_an_empty_one() -> None:
    with pytest.raises(TimeoutError):
        await finish(_c(_all_done(), None), "doc", within=1)


async def test_a_report_nobody_works_on_any_more_has_not_finished() -> None:
    steps = [s for s in _all_done() if s["stage_name"] not in ("index", "embedding")]
    with pytest.raises(AssertionError, match="never started: .*index"):
        await finish(_c([*steps, _step("embedding", "failed")]), "doc", within=1)


async def test_a_step_recorded_as_running_is_waited_for() -> None:
    with pytest.raises(TimeoutError, match="running: index"):
        await finish(_c([*_all_done(), _step("index", "running")]), "doc", within=1)


async def test_the_latest_run_of_a_step_counts() -> None:
    await finish(_c([_step("ocr", "failed"), *_all_done()]), "doc", within=1)


async def test_a_stop_needs_a_reason() -> None:
    assert (await stop(_c([_step("ocr", "failed", "refused")]), "doc", "ocr", within=1)
            )["error"] == "refused"
    with pytest.raises(AssertionError, match="does not say why"):
        await stop(_c([_step("ocr", "failed")]), "doc", "ocr", within=1)
    with pytest.raises(AssertionError, match="did not stop"):
        await stop(_c([_step("ocr", "done")]), "doc", "ocr", within=1)


@pytest.mark.parametrize("error", [AssertionError("x"), TimeoutError("x")])
def test_what_goes_wrong_before_the_fault_is_not_the_expected_failure(error: Exception) -> None:
    with pytest.raises(FaultNotInjected) as raised, setting_up():
        raise error
    assert not isinstance(raised.value, AssertionError | TimeoutError)
