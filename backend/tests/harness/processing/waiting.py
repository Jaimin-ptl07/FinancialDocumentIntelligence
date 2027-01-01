"""What a cluster decides and waits for, apart from Docker so it can be tested alone."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence, Set
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx

_POLL_SECONDS = 0.2

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Queue:
    """The pipeline's messages: waiting for a worker, and held by one."""

    waiting: int
    held: int

    @property
    def empty(self) -> bool:
        return self.waiting == self.held == 0


class Snapshot:
    """Every step of every Report at one moment, oldest first; the queue, or None when
    RabbitMQ did not say; and the Reports whose Processing run is open."""

    def __init__(self, steps: Sequence[dict[str, object]], queue: Queue | None = None,
                 open_runs: Set[str] = frozenset()) -> None:
        self.steps = steps
        self.queue = queue
        self.open_runs = open_runs

    def latest(self, doc_id: str, step: str) -> str | None:
        """The status of the newest run of `step`, or None if it never started."""
        runs = [s for s in self.steps if s["doc_id"] == doc_id and s["stage_name"] == step]
        return str(runs[-1]["status"]) if runs else None


class ReplicaCrashed(RuntimeError):
    """A worker, API or relay exited though no scenario killed it."""


class Unreadable(RuntimeError):
    """The state of the cluster could not be read, so nothing is known about it.
    Never an `AssertionError` or `TimeoutError`: it says nothing about the product."""


class Replicas:
    """Which replicas, by container id, a scenario has killed and not started again."""

    def __init__(self) -> None:
        self._killed: list[tuple[str, str]] = []

    def killed(self, role: str, id: str) -> None:
        self._killed.append((role, id))

    def started(self, role: str, id: str) -> None:
        self._killed.remove((role, id))

    def to_restart(self, role: str) -> str | None:
        """The one killed first."""
        return next((id for of, id in self._killed if of == role), None)

    def crashed(self, names: Mapping[str, str],
                list_exited: Callable[[], Collection[str]]) -> list[str]:
        """The names (id -> name) of those that exited by themselves. One that a
        scenario kills or starts while they are listed has not crashed: it is
        known as killed before the listing, or after it."""
        killed = self._killed_ids()
        exited = list_exited()
        killed |= self._killed_ids()
        return [name for id, name in names.items() if id in exited and id not in killed]

    def _killed_ids(self) -> set[str]:
        return {id for _, id in self._killed}


async def wait_for(read: Callable[[], Awaitable[Snapshot]], predicate: Callable[[Snapshot], bool],
                   timeout_s: float, *, transient: tuple[type[Exception], ...],
                   logs: Callable[[], str]) -> float:
    """Wait until `predicate` holds; returns the seconds it took. A `transient`
    error means the steps cannot be read just now; any other ends the wait. Raises
    TimeoutError when the state was not reached, and `Unreadable` when it could not
    be read at the end."""
    started = time.monotonic()
    snapshot = Snapshot([])
    while True:
        reached, unreadable = False, ""
        try:
            snapshot = await read()
            reached = predicate(snapshot)
            if snapshot.queue is None:
                unreadable = "\nRabbitMQ cannot be read"
        except transient as exc:
            unreadable = f"\nPostgres cannot be read: {exc!r}"
        elapsed = time.monotonic() - started
        # First: a state seen too late was not reached in time.
        if elapsed > timeout_s:
            steps = "\n".join(
                f"{s['doc_id']} {s['stage_name']}: {s['status']} {s['error'] or ''}"
                for s in snapshot.steps) or "(no steps)"
            report = (f"not reached in {timeout_s} s{unreadable}\n{steps}\n"
                      f"{await asyncio.to_thread(logs)}")
            raise Unreadable(report) if unreadable else TimeoutError(report)
        if reached:
            return elapsed
        await asyncio.sleep(_POLL_SECONDS)


async def hold_still[T](read: Callable[[], Awaitable[T]], settled: Callable[[T], bool],
                        *, seconds: float, timeout_s: float) -> T:
    """Wait until what `read` gives is `settled` and stays the same for `seconds`.
    One look is not enough: a moment between two steps looks like the end."""
    deadline = time.monotonic() + timeout_s
    state = await read()
    since = time.monotonic()
    while not settled(state) or time.monotonic() - since < seconds:
        if time.monotonic() > deadline:
            raise TimeoutError(f"it does not settle within {timeout_s:.0f} s: {state}")
        await asyncio.sleep(_POLL_SECONDS)
        latest = await read()
        if latest != state:
            state, since = latest, time.monotonic()
    return state


async def find_connection(client: httpx.AsyncClient, check_inside: Callable[[], None],
                          timeout_s: float) -> None:
    """Leave `client` with an open connection on which the API has answered.

    While Docker Desktop is busy, its port forwarding leaves some new connections
    from the host hanging: they never reach the container, which serves others
    meanwhile. So `GET /health`, safe to repeat, is sent on new connections until
    one works, for up to `timeout_s`, and each time one was lost is logged.

    After each lost connection `check_inside` must find the API answering in its
    own container, where nothing is forwarded, or the test fails at once; so does
    an answer other than 200. An API that is dead, or hangs for long, therefore
    fails. One that hangs only briefly, and answers again by the time of the check,
    does not, however often it does so within `timeout_s`: only the log shows it."""
    started = time.monotonic()
    lost = 0
    while True:
        try:
            response = await client.get("/health", timeout=5)
            break
        except httpx.TransportError:
            lost += 1
            await asyncio.to_thread(check_inside)
            if time.monotonic() - started > timeout_s:
                raise
    if response.status_code != 200:
        raise RuntimeError(f"/health answered {response.status_code}: {response.text[:500]}")
    if lost:
        logger.warning("%d connection(s) to the API were lost before one worked, after %.0f s",
                       lost, time.monotonic() - started)


def run_all(actions: Iterable[Callable[[], object]],
            ignore: type[Exception]) -> list[Exception]:
    """Run every action, whatever becomes of the others; returns their errors."""
    with ThreadPoolExecutor() as pool:
        running = [pool.submit(action) for action in actions]
    errors = (r.exception() for r in running)
    return [e for e in errors if isinstance(e, Exception) and not isinstance(e, ignore)]


def raise_or_note(message: str, errors: Sequence[Exception], own: BaseException | None) -> None:
    """Raise `errors`, or only add them to the error the test already has."""
    if not errors:
        return
    if own is None:
        raise ExceptionGroup(message, errors)
    for error in errors:
        own.add_note(f"{message}: {error!r}")
