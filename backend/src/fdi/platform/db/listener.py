"""One Postgres LISTEN connection on one channel, owned by one task
(registry R5 Task 5.1b, #121).

Generic: a DSN, a channel and a callback. The callback runs on every
notification and once as soon as listening begins -- anything sent before
then was missed, so a listener that (re)connects says so the same way a
notification would. `kick()` starts the connection in the background and
never waits on it; a start (successful or not) is attempted at most once per
`retry_seconds`, so a failed connect, or a dropped connection, is retried on
the first `kick()` after its window.

One running event loop per instance; not thread-safe. The connection belongs
to the task that opened it and is always released when that task ends --
`close()`, the loop's shutdown cancelling it, or the connection dropping.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Any, Final

import asyncpg
import structlog

log = structlog.get_logger(__name__)

CONNECT_TIMEOUT: Final = 5.0
CLOSE_TIMEOUT: Final = 2.0


class PgListener:
    """LISTEN `channel` on `dsn` (an asyncpg DSN), calling `on_notify()` for
    each notification and once when listening begins. Logs as `<name>.*`."""

    def __init__(
        self,
        dsn: str,
        channel: str,
        on_notify: Callable[[], None],
        *,
        retry_seconds: float,
        connect_timeout: float = CONNECT_TIMEOUT,
        close_timeout: float = CLOSE_TIMEOUT,
        name: str = "pg_listener",
    ) -> None:
        self._dsn = dsn
        self._channel = channel
        self._on_notify = on_notify
        self._retry = retry_seconds
        self._connect_timeout = connect_timeout
        self._close_timeout = close_timeout
        self._name = name
        self._conn: Any = None
        self._task: asyncio.Task[None] | None = None
        self._next_start_at = 0.0
        self._closed = False

    @property
    def listening(self) -> bool:
        """True while the LISTEN connection is up."""
        return self._conn is not None

    def kick(self) -> None:
        """Start listening in the background unless already listening or
        starting, closed, or a start was attempted within `retry_seconds`.
        Never awaits; call it from the running loop."""
        if self._closed or self._conn is not None:
            return
        if self._task is not None and not self._task.done():
            return
        now = time.monotonic()
        if now < self._next_start_at:
            return
        self._next_start_at = now + self._retry
        self._task = asyncio.get_running_loop().create_task(
            self._run(), name=f"{self._name}-listen")

    async def close(self) -> None:
        """Stop for good: cancel the task (which releases the connection) and
        never start again."""
        self._closed = True
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        """Own the connection for its whole life: connect, LISTEN, then wait
        until cancelled or the connection drops; always release it."""
        conn: Any = None
        try:
            conn = await asyncio.wait_for(asyncpg.connect(self._dsn), self._connect_timeout)
            lost: asyncio.Future[None] = asyncio.get_running_loop().create_future()

            def on_lost(*_a: object) -> None:
                if not lost.done():
                    lost.set_result(None)

            conn.add_termination_listener(on_lost)
            await conn.add_listener(self._channel, self._on_message)
            if self._closed:
                return
            if conn.is_closed():  # dropped before the termination listener could see it
                log.warning(f"{self._name}.listen_dropped")
                return
            self._conn = conn
            self._on_notify()  # anything sent before LISTEN began was missed
            await lost
            if not self._closed:
                log.warning(f"{self._name}.listen_dropped")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the caller degrades without it
            log.warning(f"{self._name}.listen_failed", error=repr(exc))
        finally:
            if self._conn is conn:
                self._conn = None
            if conn is not None:
                await self._release(conn)

    async def _release(self, conn: Any) -> None:
        """Close the connection; when closing hangs, fails or is cancelled,
        cancel the close (never leave it pending) and terminate. A cancel is
        passed on once the connection is released."""
        closing = asyncio.ensure_future(conn.close())
        try:
            await asyncio.wait_for(asyncio.shield(closing), self._close_timeout)
        except BaseException as exc:
            closing.cancel()
            with contextlib.suppress(Exception):
                conn.terminate()
            with contextlib.suppress(BaseException):
                await asyncio.wait({closing}, timeout=self._close_timeout)
            if not closing.cancelled() and closing.done():
                closing.exception()  # retrieved: never "exception was never retrieved"
            if isinstance(exc, asyncio.CancelledError):
                raise

    def _on_message(self, *_args: object) -> None:
        self._on_notify()
