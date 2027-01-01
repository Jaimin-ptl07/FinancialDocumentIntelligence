"""What a failure scenario waits for and checks about its Report.

An `AssertionError`, a `TimeoutError` or a `ReplicaCrashed` says the product did not
do what it should, which an `xfail` mark may expect. Whatever goes wrong before the
fault has happened is `FaultNotInjected`, which no mark expects.
"""

import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Protocol

import fdi.workers.composition  # noqa: F401  -- registers every step
from fdi.modules.documents import REGISTRY, DagResolver
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.stores import Stores
from tests.harness.processing.waiting import Queue, ReplicaCrashed, Snapshot, hold_still

_RESOLVER = DagResolver(REGISTRY.all())
# Every step an upload leads to.
STEPS = _RESOLVER.plan("ocr")
AFTER_SEMANTIC = frozenset(_RESOLVER.plan("semantic")) - {"semantic"}

# With no message and no open step for so long, nothing will happen any more.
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


class Until(Protocol):
    async def __call__(self, predicate: object, timeout_s: float) -> float: ...


class System(Protocol):
    """The part of `Cluster` used here."""

    stores: Stores
    until: Until

    async def logs(self) -> str: ...


def steps_of(snapshot: Snapshot, doc_id: str) -> dict[str, str]:
    """Step -> the status of its latest run, for every step that has one."""
    return {str(s["stage_name"]): str(s["status"])
            for s in snapshot.steps if s["doc_id"] == doc_id}


def is_finished(snapshot: Snapshot, doc_ids: Sequence[str]) -> bool:
    """Every step of every Report is done, and no message is left to repeat one."""
    return (snapshot.queue is not None and snapshot.queue.empty
            and all(steps_of(snapshot, d).get(step) == "done" for d in doc_ids for step in STEPS))


def describe(snapshot: Snapshot, doc_ids: Sequence[str]) -> str:
    def one(doc_id: str) -> str:
        latest = steps_of(snapshot, doc_id)
        done = sum(latest.get(step) == "done" for step in STEPS)
        parts = [f"{done} of {len(STEPS)} steps done"]
        parts += [f"{status}: {', '.join(names)}" for status in ("failed", "running", "queued")
                  if (names := [n for n, s in latest.items() if s == status])]
        if missing := [step for step in STEPS if step not in latest]:
            parts.append(f"never started: {', '.join(missing)}")
        return "; ".join(parts)

    unfinished = [d for d in doc_ids if not is_finished(
        Snapshot(snapshot.steps, Queue(0, 0)), [d])]
    if len(doc_ids) == 1:
        return one(doc_ids[0])
    return f"{len(unfinished)} of {len(doc_ids)} Reports unfinished" + "".join(
        f" | {one(d)}" for d in unfinished[:3])


class AtRest:
    """A predicate for `until`: nothing is queued, running or on its way for the
    Reports, and that has been so for a while. A step recorded as running though no
    worker has it is not rest: whoever should notice it may still do so."""

    def __init__(self, doc_ids: Sequence[str]) -> None:
        self._doc_ids = doc_ids
        self._since: float | None = None

    def __call__(self, snapshot: Snapshot) -> bool:
        quiet = (snapshot.queue is not None and snapshot.queue.empty
                 and not any(s["status"] in ("queued", "running") for s in snapshot.steps
                             if s["doc_id"] in self._doc_ids))
        if not quiet:
            self._since = None
            return False
        if self._since is None:
            self._since = time.monotonic()
        return time.monotonic() - self._since >= _REST_SECONDS


async def finish(c: System, *doc_ids: str, within: float) -> None:
    """Wait until every step of the Reports is done. Fails as soon as nothing is left
    that could still finish them, or after `within` seconds."""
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


async def stop(c: System, doc_id: str, step: str, *, within: float) -> dict[str, object]:
    """Wait until nothing is left to do for the Report; returns the last run of
    `step`, which must have failed and say why."""
    last = Snapshot([])
    at_rest = AtRest([doc_id])

    def ended(snapshot: Snapshot) -> bool:
        nonlocal last
        last = snapshot
        return bool(steps_of(snapshot, doc_id)) and at_rest(snapshot)

    try:
        await c.until(ended, timeout_s=within)
    except TimeoutError as exc:
        raise TimeoutError(f"still trying after {within:.0f} s: "
                           f"{describe(last, [doc_id])}\n{exc}") from exc
    runs = [s for s in last.steps if s["doc_id"] == doc_id and s["stage_name"] == step]
    assert runs and runs[-1]["status"] == "failed", (
        f"{step} did not stop: {describe(last, [doc_id])}")
    assert runs[-1]["error"], f"{step} does not say why it stopped"
    return runs[-1]


async def settle(c: System, doc_id: str) -> None:
    """Wait until the queue is empty and the Report's steps no longer change: a step
    runs again when a later one finishes, so one look may fall between two runs."""
    async def look() -> tuple[Queue, tuple[tuple[object, object], ...]]:
        steps = await c.stores.steps(doc_id)
        return await c.stores.queue(), tuple((s["id"], s["status"]) for s in steps)

    await hold_still(look, lambda seen: seen[0].empty,
                     seconds=_SETTLE_SECONDS, timeout_s=_SETTLE_TIMEOUT)


async def assert_clean(c: System, azure: FakeAzure, doc_id: str) -> None:
    """After every scenario: nothing is left running or stored twice, and what can
    be searched is exactly what the Report was split into."""
    await settle(c, doc_id)
    running = [s["stage_name"] for s in await c.stores.steps(doc_id) if s["status"] == "running"]
    assert not running, (f"{len(running)} step(s) no worker has are still recorded as running: "
                         f"{', '.join(map(str, running))}")
    repeated = await c.stores.duplicates("financial_fact", doc_id)
    assert repeated == 0, f"{repeated} Financial fact(s) are stored twice"
    stored, expected = azure.vectors_of(doc_id), await c.stores.chunk_ids(doc_id)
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
        began = run["created_at"]
        if run["stage_name"] == step and isinstance(began, datetime) and began > since:
            return round((began - since).total_seconds(), 1)
    return None
