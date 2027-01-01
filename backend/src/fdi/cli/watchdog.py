"""Ends a relay that waits for an answer that will never come.

A connection cut without a reset stays silent for ever: the duty that waits on it never
returns, nothing raises, and every recovery stops. Cancelling the duty would wait for the
same connection (`fdi.infrastructure.db.bounded`), so the process ends instead and
Docker starts it again (`restart: unless-stopped`). Nothing is lost: whatever the relay
had not committed is found again."""

import asyncio
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import TracebackType
from typing import Self

import structlog
from sqlalchemy import Engine, event, text
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.db.bounded import BoundedTransactions

log = structlog.get_logger(__name__)

PROBE_SECONDS = 10.0


def _end_process() -> None:
    # Not `sys.exit`: it ends only this thread, and the other one will never notice.
    sys.stdout.flush()
    os._exit(1)


class Watchdog:
    """Calls `end` once there has been no `progress` for `stuck_after` seconds although
    the database answers. While it does not, waiting is right, and the time starts again
    once it does."""

    def __init__(
        self, *, stuck_after: float, database_answers: Callable[[], bool],
        end: Callable[[], None] = _end_process,
    ) -> None:
        self._stuck_after, self._database_answers, self._end = stuck_after, database_answers, end
        self._last = time.monotonic()
        self._left = threading.Event()
        self._thread = threading.Thread(target=self._watch, name="watchdog", daemon=True)

    def progress(self) -> None:
        self._last = time.monotonic()

    def __enter__(self) -> Self:
        self.progress()
        self._thread.start()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._left.set()
        self._thread.join()

    def _is_stuck(self) -> bool:
        return time.monotonic() - self._last >= self._stuck_after

    def _watch(self) -> None:
        while not self._left.wait(self._stuck_after / 10):
            if not self._is_stuck():
                continue
            if not self._database_answers():
                log.warning("relay.waiting_for_database")
                self.progress()
            elif self._is_stuck() and not self._left.is_set():  # still, after the question
                log.critical("relay.stuck", seconds=round(time.monotonic() - self._last))
                self._end()
                return


def answers(database_url: str, *, seconds: float = PROBE_SECONDS) -> bool:
    """Whether Postgres answers on a new connection. Runs its own event loop, so call it
    from a thread that has none."""

    async def ask(s: AsyncSession) -> None:
        await s.execute(text("SELECT 1"))

    async def probe() -> None:
        transactions = BoundedTransactions(database_url)
        try:
            await transactions.run(ask, seconds=seconds)
        finally:
            await transactions.close()

    try:
        asyncio.run(probe())
    except Exception as exc:  # noqa: BLE001 -- whatever the reason, it is not up
        log.info("relay.database_probe_failed", error=repr(exc))
        return False
    return True


@contextmanager
def count_statements(progress: Callable[[], None]) -> Iterator[None]:
    """Call `progress` after each statement of the calling task, on any engine: a duty
    with a lot to do is slow, not stuck. Other tasks do not count, because they could
    hide that this one hangs."""
    watched = asyncio.current_task()

    def ended(*_: object) -> None:
        if _current_task() is watched:
            progress()

    event.listen(Engine, "after_cursor_execute", ended)
    try:
        yield
    finally:
        event.remove(Engine, "after_cursor_execute", ended)


def _current_task() -> asyncio.Task[object] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:  # a statement in a thread without an event loop
        return None
