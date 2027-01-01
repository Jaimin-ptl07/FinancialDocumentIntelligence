"""What a failure scenario waits for and checks about its Report.

An `AssertionError`, a `TimeoutError` or a `ReplicaCrashed` says the product did not
do what it should, which an `xfail` mark may expect. Whatever goes wrong before the
fault has happened is `FaultNotInjected`, which no mark expects.
"""

import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Protocol

import fdi.workers.composition  # noqa: F401  -- registers every step
from fdi.modules.documents import REGISTRY, DagResolver
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.stores import Stores
from tests.harness.processing.waiting import Queue, ReplicaCrashed, Snapshot, hold_still

_RESOLVER = DagResolver(REGISTRY.all())
# Every step an upload leads to.
STEPS = _RESOLVER.plan("ocr")
FROM_MAPPING = frozenset(_RESOLVER.plan("fog_mapping"))
AFTER_SEMANTIC = frozenset(_RESOLVER.plan("semantic")) - {"semantic"}

_OPEN = ("queued", "running")

# The sections of the report, for each of which `semantic` asks one label.
SECTIONS = 8

# With nothing that can move for so long, nothing will happen any more: a request to
# process the Report again may still be on its way.
_REST_SECONDS = 10.0
_SETTLE_SECONDS = 3.0
_SETTLE_TIMEOUT = 30.0


class FaultNotInjected(RuntimeError):
    """The scenario did not get as far as its fault, so it proves nothing."""


@contextmanager
def setting_up() -> Iterator[None]:
    """Around everything up to the fault: a failure here is the harness's."""
    try:
        yield
    except (AssertionError, TimeoutError, ReplicaCrashed) as exc:
        raise FaultNotInjected(f"before the fault: {exc}") from exc


class System(Protocol):
    """The part of `Cluster` used here."""

    stores: Stores

    async def until(self, predicate: Callable[[Snapshot], bool], timeout_s: float) -> float: ...

    async def logs(self) -> str: ...


def steps_of(snapshot: Snapshot, doc_id: str) -> dict[str, str]:
    """Step -> the status of its latest run, for every step that has one."""
    return {str(s["stage_name"]): str(s["status"])
            for s in snapshot.steps if s["doc_id"] == doc_id}


def is_processed(snapshot: Snapshot, doc_ids: Sequence[str]) -> bool:
    """Every step of every Report is done and its Processing run has ended."""
    return (snapshot.open_runs.isdisjoint(doc_ids)
            and all(steps_of(snapshot, d).get(step) == "done" for d in doc_ids for step in STEPS))


def is_finished(snapshot: Snapshot, doc_ids: Sequence[str]) -> bool:
    """They are processed and no message is left, of any Report: what follows a step is
    done before its message is given back."""
    return (snapshot.queue is not None and snapshot.queue.empty
            and is_processed(snapshot, doc_ids))


def describe(snapshot: Snapshot, doc_ids: Sequence[str]) -> str:
    def one(doc_id: str) -> str:
        latest = steps_of(snapshot, doc_id)
        done = sum(latest.get(step) == "done" for step in STEPS)
        parts = [f"{done} of {len(STEPS)} steps done"]
        parts += [f"{status}: {', '.join(names)}" for status in ("failed", "running", "queued")
                  if (names := [n for n, s in latest.items() if s == status])]
        if missing := [step for step in STEPS if step not in latest]:
            parts.append(f"never started: {', '.join(missing)}")
        if doc_id in snapshot.open_runs:
            parts.append("its Processing run is open")
        return "; ".join(parts)

    unfinished = [d for d in doc_ids if not is_finished(
        Snapshot(snapshot.steps, Queue(0, 0), snapshot.open_runs), [d])]
    if len(doc_ids) == 1:
        return one(doc_ids[0])
    return f"{len(unfinished)} of {len(doc_ids)} Reports unfinished" + "".join(
        f" | {one(d)}" for d in unfinished[:3])


class AtRest:
    """A predicate for `until`: nothing can move the Reports any more, and that has
    been so for a while. A quiet queue alone does not say so. A step that lost its worker
    or its message, or waits for a retry, is sent again from Postgres, and an open
    Processing run is repaired or closed. So each is waited for, however long it takes;
    the scenario's bound says when that is too long."""

    def __init__(self, doc_ids: Sequence[str]) -> None:
        self._doc_ids = doc_ids
        self._steps: list[tuple[object, object]] = []
        self._since: float | None = None

    def __call__(self, snapshot: Snapshot) -> bool:
        runs = [s for s in snapshot.steps if s["doc_id"] in self._doc_ids]
        if (snapshot.queue is None or not snapshot.queue.empty
                or not snapshot.open_runs.isdisjoint(self._doc_ids)
                or any(s["status"] in _OPEN for s in runs)):
            self._since = None
            return False
        steps = [(s.get("id"), s["status"]) for s in runs]
        if self._since is None or steps != self._steps:
            self._steps, self._since = steps, time.monotonic()
        return time.monotonic() - self._since >= _REST_SECONDS


async def finish(c: System, azure: FakeAzure, *doc_ids: str, within: float) -> None:
    """Wait until every step of the Reports is done, and check that nothing is missing
    in what they made. Fails as soon as nothing is left that could still finish them,
    or after `within` seconds."""
    at_rest = AtRest(doc_ids)
    last = Snapshot([])

    def ended(snapshot: Snapshot) -> bool:
        nonlocal last
        last = snapshot
        return is_finished(snapshot, doc_ids) or at_rest(snapshot)

    try:
        await c.until(ended, timeout_s=within)
    except TimeoutError as exc:
        raise TimeoutError(
            f"not finished after {within:.0f} s: {describe(last, doc_ids)}\n{exc}") from exc
    if not is_finished(last, doc_ids):
        raise AssertionError(f"processing came to rest unfinished: {describe(last, doc_ids)}\n"
                             f"{await c.logs()}")
    _assert_all_answered(azure)
    for doc_id in doc_ids:
        await _assert_whole(c, doc_id)


def _assert_all_answered(azure: FakeAzure) -> None:
    unanswered = len(set(azure.chat_requests) - set(azure.chat_calls))
    assert not unanswered, f"{unanswered} question(s) were asked and never answered"
    labelled = len(set(azure.labels.answered))
    assert labelled == SECTIONS, f"{labelled} of {SECTIONS} sections were labelled"


async def _assert_whole(c: System, doc_id: str) -> None:
    """Every step is done, which does not say that it did all of its work."""
    lost = {step: n for step, (n, _) in (await _losses(c, doc_id)).items()}
    assert not lost, f"finished with failed calls stored as answers: {_listed(lost)}"
    projections = await c.stores.rows(
        "SELECT status, observation_count, reason FROM financial_projection WHERE doc_id = $1",
        doc_id)
    assert projections and projections[0]["status"] == "projected" and projections[0][
        "observation_count"], f"finished with no Financial facts: {projections}"
    await _assert_run_ended_as(c, doc_id, "complete")


async def _assert_run_ended_as(c: System, doc_id: str, expected: str) -> None:
    outcome = await c.stores.run_outcome(doc_id)
    assert outcome == expected, f"its Processing run ended as {outcome}, not {expected}"


async def unreported_losses(c: System, doc_id: str) -> dict[str, int]:
    """Step -> how much is missing in its result because a call failed, for the steps
    that are done and do not say so (`gaps`, which E2 adds)."""
    return {step: n for step, (n, reported) in (await _losses(c, doc_id)).items() if not reported}


async def _losses(c: System, doc_id: str) -> dict[str, tuple[int, bool]]:
    """Of the steps whose latest run is done: step -> (how much failed calls left out,
    whether the run says so)."""
    latest = {str(s["stage_name"]): s for s in await c.stores.steps(doc_id)}
    losses = {}
    for step, count in _LEFT_OUT.items():
        run = latest.get(step)
        if run is not None and run["status"] == "done":
            left_out = count(await c.stores.result(doc_id, step))
            if left_out:
                losses[step] = left_out, bool(run.get("gaps"))
    return losses


def _sections_stored_as_other(semantic: Any) -> int:
    return int(semantic["failed_sections"])


def _lines_nobody_mapped(fog_mapping: Any) -> int:
    return sum(line["reason"] == "model_call_failed"
               for basis in fog_mapping["bases"].values() for line in basis["unmapped"])


_LEFT_OUT: Mapping[str, Callable[[Any], int]] = {
    "semantic": _sections_stored_as_other, "fog_mapping": _lines_nobody_mapped}


def _listed(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{name}: {n}" for name, n in counts.items())


async def stop(c: System, doc_id: str, step: str, *, within: float,
               at_most: int | None = None, outcome: str = "stopped") -> dict[str, object]:
    """Wait until nothing is left to do for the Report, or until `step` was tried more
    than `at_most` times; returns its last run, which must have failed and say why. The
    Processing run must end as `outcome`: with gaps if the Report can still be searched or
    has figures. Every step that does not need `step` must be done."""
    last = Snapshot([])
    at_rest = AtRest([doc_id])

    def runs() -> list[dict[str, object]]:
        return [s for s in last.steps if s["doc_id"] == doc_id and s["stage_name"] == step]

    def too_often() -> bool:
        return at_most is not None and attempts(runs()) > at_most

    def ended(snapshot: Snapshot) -> bool:
        nonlocal last
        last = snapshot
        return too_often() or (bool(steps_of(snapshot, doc_id)) and at_rest(snapshot))

    try:
        await c.until(ended, timeout_s=within)
    except TimeoutError as exc:
        raise TimeoutError(f"still trying after {within:.0f} s: "
                           f"{describe(last, [doc_id])}\n{exc}") from exc
    assert not too_often(), f"{attempts(runs())} attempts at {step}, and it goes on"
    assert runs() and runs()[-1]["status"] == "failed", (
        f"{step} did not stop: {describe(last, [doc_id])}")
    assert runs()[-1]["error"], f"{step} does not say why it stopped"
    latest = steps_of(last, doc_id)
    lost = [s for s in STEPS if s not in _RESOLVER.plan(step) and latest.get(s) != "done"]
    assert not lost, f"steps that do not need {step} are not done: {', '.join(lost)}"
    await _assert_run_ended_as(c, doc_id, outcome)
    return runs()[-1]


def attempts(runs: Sequence[dict[str, object]]) -> int:
    """How often a step was tried: its own number, once E2 counts attempts."""
    numbered = max((int(str(run.get("attempt") or 1)) for run in runs), default=0)
    return numbered if numbered > 1 else len(runs)


async def most_attempts(c: System, *doc_ids: str) -> int:
    """The highest number any attempt at any step of these Reports had."""
    steps = [step for doc_id in doc_ids for step in await c.stores.steps(doc_id)]
    return max(int(str(step["attempt"])) for step in steps)


async def needing_retry(c: System, *doc_ids: str) -> int:
    """How many of the Reports did not get everything by themselves: somebody has to ask
    for the rest."""
    return sum([await c.stores.run_outcome(d) != "complete" for d in doc_ids])


async def settle(c: System, doc_id: str) -> None:
    """Wait until the queue is empty and the Report's steps no longer change: one look
    may fall between two steps."""
    async def look() -> tuple[Queue, tuple[tuple[object, object], ...]]:
        steps = await c.stores.steps(doc_id)
        return await c.stores.queue(), tuple((s["id"], s["status"]) for s in steps)

    await hold_still(look, lambda seen: seen[0].empty,
                     seconds=_SETTLE_SECONDS, timeout_s=_SETTLE_TIMEOUT)


async def assert_clean(c: System, azure: FakeAzure, doc_id: str, *, indexed: bool = True
                       ) -> None:
    """After every scenario: nothing is left open or stored twice, and what can be
    searched is exactly what the Report was split into, or nothing at all if its entries
    were refused (`indexed=False`)."""
    await settle(c, doc_id)
    left = [f"{s['stage_name']}: {s['status']}" for s in await c.stores.steps(doc_id)
            if s["status"] in _OPEN]
    assert not left, f"{len(left)} step(s) are left open: {', '.join(left)}"
    assert not await c.stores.open_runs(doc_id), "its Processing run is still open"
    # Unique constraints forbid this today; the check is for a change that drops them.
    repeated = await c.stores.duplicates("financial_fact", doc_id)
    assert repeated == 0, f"{repeated} Financial fact(s) are stored twice"
    stored = azure.vectors_of(doc_id)
    expected = await c.stores.chunk_ids(doc_id) if indexed else set()
    assert stored == expected, (f"search entries do not match the chunks: {len(stored)} stored, "
                                f"{len(expected)} chunks")


def repeated_paid_calls(azure: FakeAzure, *, reports: int = 1) -> int:
    """Calls Azure was paid for more than once since the fake was last reset. All
    Reports have the same content, so each asks every question once."""
    chat = len(azure.chat_calls) - reports * len(set(azure.chat_calls))
    return max(0, chat) + max(0, azure.ocr_submits - reports)


async def next_attempt_seconds(c: System, doc_id: str, step: str, since: datetime) -> float | None:
    """From `since` until the next attempt of `step` began; None if none did."""
    for run in await c.stores.steps(doc_id):
        # E2 writes a row when a step is queued, and `started_at` when it is taken.
        began = run["started_at"] if "started_at" in run else run["created_at"]
        if run["stage_name"] == step and isinstance(began, datetime) and began > since:
            return round((began - since).total_seconds(), 1)
    return None
