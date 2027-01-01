"""Just enough of an asyncpg connection for SQLAlchemy to run transactions on, with
a server that stops answering on command: the packets go nowhere, nothing is reset."""

import asyncio
from types import SimpleNamespace


class SilentServer:
    """Every connection made through `connect`. `silent_on` names the calls that never
    return on the connections that exist when it is set: new ones work."""

    def __init__(self) -> None:
        self.connections: list[Connection] = []

    async def connect(self, *_: object, **__: object) -> "Connection":
        self.connections.append(Connection())
        return self.connections[-1]

    def silence(self, *calls: str) -> None:
        for connection in self.connections:
            connection.silent_on = set(calls)


class Connection:
    def __init__(self) -> None:
        self.silent_on: set[str] = set()
        self.calls: list[str] = []
        self.closed = False

    async def _call(self, name: str) -> None:
        self.calls.append(name)
        if name in self.silent_on:
            await asyncio.Event().wait()

    def transaction(self, **_: object) -> SimpleNamespace:
        return SimpleNamespace(start=lambda: self._call("begin"),
                               commit=lambda: self._call("commit"),
                               rollback=lambda: self._call("rollback"))

    async def prepare(self, sql: str, **_: object) -> SimpleNamespace:
        column = SimpleNamespace(name="v", type=SimpleNamespace(oid=25))

        async def fetch(*_: object) -> list[tuple[str]]:
            await self._call("query")
            return [("PostgreSQL 18.4" if "version" in sql else "on",)]

        return SimpleNamespace(get_attributes=lambda: [column], fetch=fetch,
                               get_statusmsg=lambda: "SELECT 1")

    async def fetchrow(self, sql: str) -> None:  # the pool's ping
        await self._call("ping")

    async def set_type_codec(self, *_: object, **__: object) -> None: ...

    def is_closed(self) -> bool:
        return self.closed

    async def close(self, timeout: float | None = None) -> None:  # noqa: ASYNC109
        """A silent server does not confirm the goodbye: asyncpg waits `timeout`."""
        if self.silent_on:
            try:
                await asyncio.wait_for(asyncio.Event().wait(), timeout)
            finally:
                self.closed = True
        self.closed = True

    def terminate(self) -> None:
        self.closed = True
