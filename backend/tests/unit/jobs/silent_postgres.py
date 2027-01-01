"""A server that speaks just enough of the Postgres protocol for asyncpg and SQLAlchemy
to run transactions on, and that can go silent: one connection's packets are swallowed
from then on, with no reset, as when a network path is cut. New connections work.

The real driver matters here. How asyncpg closes a connection that does not answer is
what `LeaseThread` has to survive, and no fake of the driver would show it.

Messages: https://www.postgresql.org/docs/current/protocol-message-formats.html"""

import asyncio
import struct
import threading
from dataclasses import dataclass, field

# What `go_silent_at` takes besides the start of a statement.
LOGIN, GOODBYE = "(login)", "(goodbye)"

_SSL_REQUEST, _CANCEL_REQUEST = 80877103, 80877102


def _message(kind: bytes, body: bytes = b"") -> bytes:
    return kind + struct.pack("!i", len(body) + 4) + body


def _parameter(name: bytes, value: bytes) -> bytes:
    return _message(b"S", name + b"\0" + value + b"\0")


_LOGIN = (
    _message(b"R", struct.pack("!i", 0))  # authentication is not needed
    + _parameter(b"server_version", b"18.4") + _parameter(b"client_encoding", b"UTF8")
    + _parameter(b"standard_conforming_strings", b"on")
    + _message(b"K", struct.pack("!ii", 1, 2))  # the key for cancel requests
)
_NO_PARAMETERS = _message(b"t", struct.pack("!h", 0))
_ONE_TEXT_COLUMN = _message(
    b"T", struct.pack("!h", 1) + b"v\0" + struct.pack("!ihihih", 0, 0, 25, -1, -1, 0))


@dataclass
class Connection:
    """`statements` are in the order they were run, BEGIN and COMMIT included, and the
    login and the goodbye."""

    statements: list[str] = field(default_factory=list)
    silent: bool = False
    closed: bool = False


class SilentPostgres:
    def __enter__(self) -> "SilentPostgres":
        self.connections: list[Connection] = []
        self._silent_at: str | None = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._server = self._on_loop(asyncio.start_server(self._serve, "127.0.0.1", 0))
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"postgresql+asyncpg://u:p@127.0.0.1:{port}/d?ssl=disable"
        return self

    def __exit__(self, *exc: object) -> None:
        self._on_loop(self._close())
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join()
        self._loop.close()

    def go_silent_at(self, statement: str) -> None:
        """The next connection that sends `statement` (or `LOGIN`, `GOODBYE`) is never
        answered again."""
        self._silent_at = statement

    def _on_loop(self, work):  # type: ignore[no-untyped-def]
        return asyncio.run_coroutine_threadsafe(work, self._loop).result(timeout=10)

    async def _close(self) -> None:
        self._server.close()
        clients = asyncio.all_tasks() - {asyncio.current_task()}
        for client in clients:
            client.cancel()
        await asyncio.gather(*clients, return_exceptions=True)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection = Connection()
        try:
            if not await self._is_login(reader, writer):
                return
            self.connections.append(connection)
            self._run(connection, LOGIN)
            if not connection.silent:
                writer.write(_LOGIN + _message(b"Z", b"I"))
            await self._answer(connection, reader, writer)
        except (asyncio.IncompleteReadError, OSError):
            pass  # the client dropped the connection
        finally:
            connection.closed = True
            writer.close()

    async def _is_login(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> bool:
        """False for a cancel request, which comes on a connection of its own."""
        request = _SSL_REQUEST
        while request == _SSL_REQUEST:
            length, request = struct.unpack("!ii", await reader.readexactly(8))
            await reader.readexactly(length - 8)
            if request == _SSL_REQUEST:
                writer.write(b"N")
        return bool(request != _CANCEL_REQUEST)

    async def _answer(
        self, connection: Connection, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        prepared: dict[bytes, str] = {}
        bound = ""
        in_transaction = False
        while True:
            kind = await reader.readexactly(1)
            [length] = struct.unpack("!i", await reader.readexactly(4))
            body = await reader.readexactly(length - 4)
            if connection.silent:
                continue
            answer = b""
            if kind == b"X":
                self._run(connection, GOODBYE)
                if not connection.silent:
                    return
            elif kind == b"Q":  # a whole statement at once: BEGIN, COMMIT, ROLLBACK
                statement = body[:-1].decode().rstrip(";")
                self._run(connection, statement)
                if statement.startswith(("BEGIN", "COMMIT", "ROLLBACK")):
                    in_transaction = statement.startswith("BEGIN")
                answer = _message(b"C", statement.encode() + b"\0") + self._ready(in_transaction)
            elif kind == b"P":  # prepare
                name, statement_text = body.split(b"\0")[:2]
                prepared[name] = statement_text.decode()
                answer = _message(b"1")
            elif kind == b"D":  # describe
                no_result = prepared.get(body[1:-1], bound).strip() == ";"
                answer = _NO_PARAMETERS + (_message(b"n") if no_result else _ONE_TEXT_COLUMN)
            elif kind == b"B":  # bind
                bound = prepared[body.split(b"\0")[1]]
                answer = _message(b"2")
            elif kind == b"E":  # execute
                self._run(connection, bound)
                answer = self._result(bound)
            elif kind == b"C":  # close a prepared statement
                answer = _message(b"3")
            elif kind == b"S":  # sync
                answer = self._ready(in_transaction)
            if not connection.silent:
                writer.write(answer)

    def _run(self, connection: Connection, statement: str) -> None:
        connection.statements.append(statement)
        if self._silent_at is not None and statement.startswith(self._silent_at):
            self._silent_at, connection.silent = None, True

    @staticmethod
    def _ready(in_transaction: bool) -> bytes:
        return _message(b"Z", b"T" if in_transaction else b"I")

    @staticmethod
    def _result(statement: str) -> bytes:
        if statement.strip() == ";":  # the pool's ping
            return _message(b"I")
        value = b"PostgreSQL 18.4" if "version()" in statement else b"on"
        return (_message(b"D", struct.pack("!hi", 1, len(value)) + value)
                + _message(b"C", b"SELECT 1\0"))
