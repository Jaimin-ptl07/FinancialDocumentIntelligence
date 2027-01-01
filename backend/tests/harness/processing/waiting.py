"""What a cluster decides and waits for, apart from Docker so it can be tested alone."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor

import httpx

_POLL_SECONDS = 0.2

logger = logging.getLogger(__name__)


class Snapshot:
    """Every step of every Report at one moment, oldest first."""

    def __init__(self, steps: Sequence[dict[str, object]]) -> None:
        self.steps = steps

    def latest(self, doc_id: str, step: str) -> str | None:
        """The status of the newest run of `step`, or None if it never started."""
        runs = [s for s in self.steps if s["doc_id"] == doc_id and s["stage_name"] == step]
        return str(runs[-1]["status"]) if runs else None


class ReplicaCrashed(RuntimeError):
    """A worker, API or relay exited though no scenario killed it."""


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

    def crashed(self, names: Mapping[str, str], exited: Collection[str]) -> list[str]:
        """The names (id -> name) of those that exited by themselves."""
        killed = {id for _, id in self._killed}
        return [name for id, name in names.items() if id in exited and id not in killed]


async def wait_for(read: Callable[[], Awaitable[Snapshot]], predicate: Callable[[Snapshot], bool],
                   timeout_s: float, *, transient: tuple[type[Exception], ...],
                   logs: Callable[[], str]) -> float:
    """Wait until `predicate` holds; returns the seconds it took. A `transient`
    error means the steps cannot be read just now; any other ends the wait."""
    started = time.monotonic()
    snapshot, unreadable = Snapshot([]), ""
    while True:
        try:
            snapshot, unreadable = await read(), ""
        except transient as exc:
            unreadable = f"\nPostgres cannot be read: {exc!r}"
        elapsed = time.monotonic() - started
        # First: a state seen too late was not reached in time.
        if elapsed > timeout_s:
            steps = "\n".join(
                f"{s['doc_id']} {s['stage_name']}: {s['status']} {s['error'] or ''}"
                for s in snapshot.steps) or "(no steps)"
            raise TimeoutError(f"not reached in {timeout_s} s{unreadable}\n{steps}\n"
                               f"{await asyncio.to_thread(logs)}")
        if not unreadable and predicate(snapshot):
            return elapsed
        await asyncio.sleep(_POLL_SECONDS)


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
