"""Wake-ups for Run event streams (S6): one Postgres LISTEN per API process.

A Run event is a row in `agent_event`; its writer also NOTIFYs
`EVENT_CHANNEL` with the run id in the same transaction. Each SSE stream
waits here for its run's id, then reads the table. The table is the source
of truth, so this is only ever an optimisation: a dropped connection, a
missed notification or a listener that never started cost latency (each
stream also polls on a timeout), never an event.
"""

import asyncio
import contextlib
from collections import defaultdict
from typing import Any

import asyncpg
import structlog

from fdi.modules.agents.repositories.runs import EVENT_CHANNEL

log = structlog.get_logger(__name__)


def asyncpg_dsn(database_url: str) -> str:
    """SQLAlchemy's `postgresql+asyncpg://` URL as asyncpg's own DSN."""
    scheme, sep, rest = database_url.partition("://")
    if not sep:
        raise ValueError("not a URL")
    return f"postgresql://{rest}" if scheme.startswith("postgres") else database_url


def _closer(closed: asyncio.Event) -> Any:
    def on_terminate(_conn: Any) -> None:
        closed.set()
    return on_terminate


class RunEventNotifier:
    """Fans `NOTIFY fdi_agent_event, '<run id>'` out to the streams waiting
    on that run. Reconnects with backoff when the connection drops."""

    def __init__(self, database_url: str, *, reconnect_seconds: float = 5.0) -> None:
        self._dsn = asyncpg_dsn(database_url)
        self._reconnect = reconnect_seconds
        self._waiters: dict[str, set[asyncio.Event]] = defaultdict(set)
        self._task: asyncio.Task[None] | None = None
        self._connected = asyncio.Event()

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="run-event-notifier")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def wait(self, run_id: str, seconds: float) -> bool:
        """Wait up to `seconds` for an event on `run_id`. True if one was
        announced; False on timeout (the caller polls the table anyway)."""
        ev = asyncio.Event()
        self._waiters[run_id].add(ev)
        try:
            await asyncio.wait_for(ev.wait(), seconds)
            return True
        except TimeoutError:
            return False
        finally:
            waiters = self._waiters.get(run_id)
            if waiters is not None:
                waiters.discard(ev)
                if not waiters:
                    self._waiters.pop(run_id, None)

    def _on_notify(self, _conn: Any, _pid: int, _channel: str, payload: str) -> None:
        for ev in self._waiters.get(payload, ()):
            ev.set()

    def _wake_all(self) -> None:
        # After a reconnect, notifications sent while disconnected are lost:
        # wake every stream so each re-reads its table.
        for waiters in self._waiters.values():
            for ev in waiters:
                ev.set()

    async def _run(self) -> None:
        while True:
            conn: asyncpg.Connection | None = None
            try:
                conn = await asyncpg.connect(self._dsn)
                await conn.add_listener(EVENT_CHANNEL, self._on_notify)
                self._connected.set()
                self._wake_all()
                log.info("run_events.listening", channel=EVENT_CHANNEL)
                closed = asyncio.Event()
                conn.add_termination_listener(_closer(closed))
                await closed.wait()
                log.warning("run_events.connection_lost")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- degrade to polling, retry
                log.warning("run_events.listen_failed", error=repr(exc))
            finally:
                self._connected.clear()
                if conn is not None:
                    with contextlib.suppress(Exception):
                        await conn.close()
            await asyncio.sleep(self._reconnect)
