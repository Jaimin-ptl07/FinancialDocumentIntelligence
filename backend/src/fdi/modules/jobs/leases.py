"""Keeping a lease alive while work runs (S6, ADR-0010).

A worker that claims an Agent run or an API job holds a lease on its row:
`lease_token` + `heartbeat_at`. While it works, `LeaseKeeper` renews the
heartbeat in the background. If the worker dies, the heartbeat goes stale,
and the outbox relay's sweep re-dispatches the run or job -- a run resumes
from its last checkpoint; a job runs again.

A renewal that finds the lease gone (`LeaseLost`) means someone else now
owns the row. The keeper records that; the work checks `lost` between steps
and stops writing.

`LeaseKeeper` renews on the work's own event loop. A step of a Report blocks that
loop, so steps hold theirs with `LeaseThread` (E2 spec §4.3).
"""

import asyncio
import contextlib
import contextvars
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from dataclasses import dataclass
from types import TracebackType

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.db.bounded import BoundedTransactions
from fdi.modules.jobs.repository import LeaseLost

log = structlog.get_logger(__name__)


class LeaseKeeper:
    """Renew a lease every `interval` seconds until exited.

    `renew` performs one renewal and raises `LeaseLost` if the lease is gone.
    Any other failure (a database blip) is logged and retried at the next
    tick: one missed renewal is harmless as long as the next one lands
    before the lease goes stale (interval = a quarter of the lease)."""

    def __init__(self, renew: Callable[[], Awaitable[None]], *, interval: float) -> None:
        self._renew = renew
        self._interval = interval
        self._task: asyncio.Task[None] | None = None
        self.lost = False

    async def __aenter__(self) -> "LeaseKeeper":
        self._task = asyncio.create_task(self._loop(), name="lease-keeper")
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def check(self) -> None:
        if self.lost:
            raise LeaseLost("lease lost")

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            try:
                await self._renew()
            except LeaseLost:
                log.warning("lease.lost")
                self.lost = True
                return
            except Exception as exc:  # noqa: BLE001 -- retry at the next tick
                log.warning("lease.renew_failed", error=repr(exc))


def renewal_interval(lease_seconds: int) -> float:
    return max(lease_seconds / 4, 1.0)


# After a failed renewal, how soon the next one is sent.
RENEWAL_RETRY_SECONDS = 1.0


@dataclass(frozen=True)
class _Running:
    loop: asyncio.AbstractEventLoop
    transactions: BoundedTransactions
    stop: asyncio.Event


class LeaseThread:
    """Renew a lease from its own thread, event loop and database connections, so it
    stays alive while the work blocks.

    Build it just before sending the claim: until the first renewal, the lease counts
    from that moment. `renew` performs one renewal in the transaction it is given and
    raises `LeaseLost` if the lease is gone.

    The lease is `safe` for two thirds of its length after the last renewal that
    succeeded, counted from when that renewal was SENT: a slow database then makes
    the lease look older than it is, never younger."""

    def __init__(
        self, renew: Callable[[AsyncSession], Awaitable[None]], *,
        database_url: str, lease_seconds: int,
    ) -> None:
        self._renew = renew
        self._database_url = database_url
        # Between two renewals, and also the longest that one transaction may take:
        # renewals and the work take turns. After a renewal that got no answer, the
        # next is sent two quarters and 1 s after the last good one. For leases of 30 s
        # or more that leaves it time to answer within the two thirds.
        self._interval = lease_seconds / 4
        self._safe_seconds = lease_seconds * 2 / 3
        self._lease_seconds = lease_seconds
        self._renewed_at = time.monotonic()
        self._started: Future[_Running] = Future()
        self._thread: threading.Thread | None = None
        # Guards `_open`: work is accepted only while the loop is sure to run it. Also
        # tells `wait_until_safe` that `_open`, `_renewed_at` or `lost` has changed.
        self._gate = threading.Condition()
        self._open = False
        self.lost = False

    def __enter__(self) -> "LeaseThread":
        # The caller's context, so that what the thread logs carries its correlation id.
        context = contextvars.copy_context()
        self._thread = threading.Thread(
            target=context.run, args=(asyncio.run, self._serve()), name="lease", daemon=True)
        self._thread.start()
        try:
            self._started.result()
        except BaseException:  # it did not start, or a signal interrupted the wait
            self._stop()
            raise
        self._open = True
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop()

    def _stop(self) -> None:
        assert self._thread is not None
        if self._started.exception() is None:
            running = self._started.result()
            with self._gate:
                self._open = False
                self._gate.notify_all()
                running.loop.call_soon_threadsafe(running.stop.set)
        self._thread.join()

    def safe(self) -> bool:
        return not self.lost and time.monotonic() - self._renewed_at < self._safe_seconds

    def check(self) -> None:
        if not self.safe():
            raise LeaseLost("lease lost" if self.lost else "lease not renewed in time")

    def wait_until_safe(self) -> None:
        """For work already done: if the lease is not safe, wait for a renewal to say
        whose it is. Raises `LeaseLost` if it is someone else's, or if the lease runs
        out with no answer. Before new work that costs money, use `check` instead.

        Blocks the calling thread, as `run` does."""
        with self._gate:
            runs_out_at = self._renewed_at + self._lease_seconds
            self._gate.wait_for(lambda: self.safe() or self.lost or not self._open,
                                timeout=max(0.0, runs_out_at - time.monotonic()))
        self.check()

    def run[T](self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
        """Run `fn` in one transaction on the lease's thread, and wait for it.
        After a quarter of the lease it is given up (see `BoundedTransactions.run`).

        It runs even when the lease is no longer safe: `fn` must make its writes
        conditional on the lease token, and only the row can say who holds it. Blocks
        the calling thread, so async code calls it through `asyncio.to_thread`."""
        running = self._started.result()
        with self._gate:
            if not self._open:
                raise RuntimeError("the lease thread is not running")
            result = asyncio.run_coroutine_threadsafe(
                running.transactions.run(fn, seconds=self._interval), running.loop)
        return result.result()

    async def _serve(self) -> None:
        try:
            running = _Running(
                asyncio.get_running_loop(), BoundedTransactions(self._database_url),
                asyncio.Event())
        except BaseException as exc:  # noqa: BLE001 -- raised again by `__enter__`
            self._started.set_exception(exc)
            return
        renewals = asyncio.create_task(self._keep_renewing(running.transactions))
        self._started.set_result(running)
        try:
            await running.stop.wait()
        finally:
            running.transactions.abandon()
            unfinished = asyncio.all_tasks() - {asyncio.current_task()}
            for task in unfinished:
                task.cancel()
            await asyncio.gather(renewals, *unfinished, return_exceptions=True)
            await running.transactions.close()

    async def _keep_renewing(self, transactions: BoundedTransactions) -> None:
        while True:
            await asyncio.sleep(self._renewed_at + self._interval - time.monotonic())
            sent = time.monotonic()
            try:
                await transactions.run(self._renew, seconds=self._interval)
            except LeaseLost:
                log.warning("lease.lost")
                with self._gate:
                    self.lost = True
                    self._gate.notify_all()
                return
            except Exception as exc:  # noqa: BLE001 -- sent again until the lease is lost
                log.warning("lease.renew_failed", error=repr(exc))
                await asyncio.sleep(min(RENEWAL_RETRY_SECONDS, self._interval))
            else:
                with self._gate:
                    self._renewed_at = sent
                    self._gate.notify_all()
