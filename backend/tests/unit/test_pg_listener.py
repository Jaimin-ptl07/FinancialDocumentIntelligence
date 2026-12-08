"""The generic Postgres LISTEN connection (registry R5 Task 5.1b, #121):
one connection owned by one task, started in the background at most once
per retry window, a callback per notification -- and once when listening
begins, since anything sent before then was missed."""

import asyncio
from typing import Any

import pytest

from fdi.infrastructure.db.listener import PgListener

CONNECT = "fdi.infrastructure.db.listener.asyncpg.connect"


class Conn:
    """An asyncpg connection's LISTEN surface."""

    def __init__(self, *, closed_after_listen: bool = False, hang_on_close: bool = False
                 ) -> None:
        self.listeners: dict[str, Any] = {}
        self.on_terminate: list[Any] = []
        self._closed = False
        self._closed_after_listen = closed_after_listen
        self._hang_on_close = hang_on_close
        self.close_cancelled = False
        self.terminated = False

    async def add_listener(self, channel: str, cb: Any) -> None:
        self.listeners[channel] = cb
        if self._closed_after_listen:
            self._closed = True  # dropped between connect and add_listener's return

    def add_termination_listener(self, cb: Any) -> None:
        self.on_terminate.append(cb)

    def is_closed(self) -> bool:
        return self._closed

    def drop(self) -> None:
        self._closed = True
        for cb in self.on_terminate:
            cb(self)

    async def close(self) -> None:
        if self._hang_on_close:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.close_cancelled = True
                raise
        self.drop()

    def terminate(self) -> None:
        self.terminated = True
        self._closed = True


class Log:
    """Records the listener's log events (structlog's `capture_logs` misses a
    logger another test already cached)."""

    def __init__(self) -> None:
        self.events: list[str] = []

    def warning(self, event: str, **_kw: object) -> None:
        self.events.append(event)

    info = debug = warning


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch) -> Log:
    log = Log()
    monkeypatch.setattr("fdi.infrastructure.db.listener.log", log)
    return log


def _clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    clock = [1000.0]
    monkeypatch.setattr("fdi.infrastructure.db.listener.time.monotonic", lambda: clock[0])
    return clock


async def _until(cond: Any) -> None:
    """Yield to the loop until `cond()`; no timers (some tests freeze the
    monotonic clock the loop's timers read)."""
    for _ in range(1000):
        if cond():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition never became true")


async def _spin() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def test_notifications_and_the_start_reach_the_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = Conn()
    seen: list[str] = []
    dsns: list[str] = []

    async def connect(dsn: str) -> Conn:
        dsns.append(dsn)
        return conn

    monkeypatch.setattr(CONNECT, connect)
    listener = PgListener("postgresql://x/y", "chan", lambda: seen.append("n"),
                          retry_seconds=30.0)
    listener.kick()
    await _until(lambda: listener.listening)
    assert seen == ["n"], "starting to listen counts as a notification"
    conn.listeners["chan"](conn, 1, "chan", "")
    assert seen == ["n", "n"]
    assert dsns == ["postgresql://x/y"]
    await listener.close()
    assert not listener.listening


async def test_a_dropped_listener_restarts_after_the_backoff(
    monkeypatch: pytest.MonkeyPatch, logs: Log,
) -> None:
    clock = _clock(monkeypatch)
    conns: list[Conn] = []

    async def connect(_dsn: str) -> Conn:
        conns.append(Conn())
        return conns[-1]

    monkeypatch.setattr(CONNECT, connect)
    listener = PgListener("postgresql://x/y", "chan", lambda: None, retry_seconds=30.0,
                          name="test")
    listener.kick()
    await _until(lambda: listener.listening)
    conns[0].drop()
    await _until(lambda: not listener.listening)
    assert "test.listen_dropped" in logs.events
    listener.kick()  # inside the window: no new connection yet
    await _spin()
    assert len(conns) == 1 and not listener.listening
    clock[0] += 31
    listener.kick()
    await _until(lambda: listener.listening)
    assert len(conns) == 2
    await listener.close()


async def test_a_failed_connect_is_retried_once_per_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _clock(monkeypatch)
    calls: list[int] = []

    async def boom(_dsn: str) -> Conn:
        calls.append(1)
        raise OSError("refused")

    monkeypatch.setattr(CONNECT, boom)
    listener = PgListener("postgresql://x/y", "chan", lambda: None, retry_seconds=30.0)
    for _ in range(5):
        listener.kick()
        await _spin()
    assert len(calls) == 1
    clock[0] += 31
    listener.kick()
    await _spin()
    listener.kick()
    await _spin()
    assert len(calls) == 2
    await listener.close()


async def test_a_connection_closed_while_listening_began_is_not_awaited_forever(
    monkeypatch: pytest.MonkeyPatch, logs: Log,
) -> None:
    """The termination callback is never called for a connection already
    closed when it was registered: `is_closed()` is checked instead of waiting
    on a drop that already happened."""
    conn = Conn(closed_after_listen=True)
    seen: list[str] = []

    async def connect(_dsn: str) -> Conn:
        return conn

    monkeypatch.setattr(CONNECT, connect)
    listener = PgListener("postgresql://x/y", "chan", lambda: seen.append("n"),
                          retry_seconds=30.0, name="test")
    listener.kick()
    await asyncio.sleep(0.05)
    assert listener._task is not None and listener._task.done()
    assert not listener.listening and seen == []
    assert "test.listen_dropped" in logs.events
    await listener.close()


async def test_a_hanging_close_is_cancelled_before_terminate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No 'Task was destroyed but it is pending': the shielded close is
    cancelled, not abandoned, when it outlives the close timeout."""
    conn = Conn(hang_on_close=True)

    async def connect(_dsn: str) -> Conn:
        return conn

    monkeypatch.setattr(CONNECT, connect)
    listener = PgListener("postgresql://x/y", "chan", lambda: None, retry_seconds=30.0,
                          close_timeout=0.05)
    listener.kick()
    await _until(lambda: listener.listening)
    await asyncio.wait_for(listener.close(), 1.0)
    await asyncio.sleep(0)
    assert conn.terminated
    assert conn.close_cancelled


async def test_close_is_final(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    async def connect(_dsn: str) -> Conn:
        calls.append(1)
        return Conn()

    monkeypatch.setattr(CONNECT, connect)
    listener = PgListener("postgresql://x/y", "chan", lambda: None, retry_seconds=0.0)
    await listener.close()
    listener.kick()
    await asyncio.sleep(0.01)
    assert calls == []
