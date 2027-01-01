"""Transactions that end within a time limit, even when the server stops answering
(`BoundedTransactions`).

Cancelling is not enough. asyncpg answers a cancelled statement by asking the server to
stop it and waiting, without a limit, for the server to agree; SQLAlchemy then closes
the connection, which waits for the same. On a network path that was cut without a
reset, neither returns. So a transaction whose time is up loses its connection first
and is cancelled second: then there is nothing left to wait for."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Final

import asyncpg
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from fdi.infrastructure.db.engine import make_session_factory

# Postgres ends a transaction that holds a lock others need once it has stood idle for so
# long. A process that is frozen cannot give up by itself, and its connection stays open.
IDLE_LIMIT: Final = "60s"


class BoundedTransactions:
    """One transaction at a time, each on a new connection. Connecting takes some
    milliseconds; in return no transaction can inherit a broken connection, and there
    is no pool whose only place a cancelled one could keep.

    Create, use and close it on one event loop."""

    def __init__(self, url: str) -> None:
        # What is written here can be text of a Report, and errors are logged.
        self._engine = create_async_engine(
            url, poolclass=NullPool, async_creator=self._connect, hide_parameters=True)
        self._sessions = make_session_factory(self._engine)
        self._connection: asyncpg.Connection | None = None
        self._turn = asyncio.Lock()

    async def _connect(self) -> asyncpg.Connection:
        """What SQLAlchemy would do, but keeping hold of the connection: it runs its
        set-up queries on it before anyone else sees it."""
        args, options = self._engine.dialect.create_connect_args(self._engine.url)
        options["server_settings"] = {
            **options.get("server_settings", {}),
            "idle_in_transaction_session_timeout": IDLE_LIMIT}
        self._connection = await asyncpg.connect(*args, **options)
        return self._connection

    async def run[T](
        self, fn: Callable[[AsyncSession], Awaitable[T]], *, seconds: float
    ) -> T:
        """Commit what `fn` did, or raise. It is given up after `seconds`, waiting for
        its turn included: with `TimeoutError`, or, if it was still connecting, with
        the driver's error for a lost connection (`connection_failed` knows both). If
        the commit had been sent by then, nobody knows whether it happened."""
        loop = asyncio.get_running_loop()
        has_turn = False
        async with asyncio.timeout(None) as limit:
            def give_up() -> None:
                if has_turn:
                    self._drop()
                limit.reschedule(loop.time())

            timer = loop.call_later(seconds, give_up)
            try:
                async with self._turn:
                    has_turn = True
                    return await self._commit(fn)
            finally:
                timer.cancel()

    async def _commit[T](self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
        # Not `async with sessions()`: it closes the session in a shielded task, which
        # a cancellation stops waiting for but does not stop.
        s = self._sessions()
        try:
            result = await fn(s)
            await s.commit()  # and close the connection
            return result
        except BaseException:
            # Not a rollback, which could wait for ever: the server undoes the work of
            # a connection that is gone.
            self._drop()
            await s.invalidate()
            raise

    def _drop(self) -> None:
        if self._connection is not None:
            self._connection.terminate()

    def abandon(self) -> None:
        """Make the transaction in progress fail now. Call it before cancelling one."""
        if self._turn.locked():
            self._drop()

    async def close(self) -> None:
        await self._engine.dispose()
