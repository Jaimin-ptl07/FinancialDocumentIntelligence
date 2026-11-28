"""Keeping a lease alive while work runs (S6, ADR-0010).

A worker that claims an Agent run or an API job holds a lease on its row:
`lease_token` + `heartbeat_at`. While it works, `LeaseKeeper` renews the
heartbeat in the background. If the worker dies, the heartbeat goes stale,
and the outbox relay's sweep re-dispatches the run or job -- a run resumes
from its last checkpoint; a job runs again.

A renewal that finds the lease gone (`LeaseLost`) means someone else now
owns the row. The keeper records that; the work checks `lost` between steps
and stops writing.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from types import TracebackType

import structlog

from fdi.platform.db.agent_repository import LeaseLost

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
