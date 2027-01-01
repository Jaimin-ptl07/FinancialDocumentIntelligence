"""LangGraph's Postgres checkpointer, in its own schema (S6, ADR-0009).

Agent runs' graph state lives in LangGraph's checkpoint tables -- the ONLY
place it lives; `agent_run` holds the application record. Those tables are
not Alembic's: they sit in the `langgraph` schema, created by an explicit
deploy step (`fdi-agent setup-checkpoints`, beside `alembic upgrade head`),
never at task start -- `setup()` runs `CREATE INDEX CONCURRENTLY`, which
two workers starting together must not race on.

psycopg 3 is used here and only here (the official saver requires it).
Application data stays on asyncpg. The connection is opened inside the
caller's event loop and closed with it -- the worker's one-loop-per-task rule
(workers/tasks.py rule 4) applies to it exactly as to the SQLAlchemy engine.
"""

import asyncio
import sys
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Final
from urllib.parse import quote, urlsplit, urlunsplit

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row

CHECKPOINT_SCHEMA: Final = "langgraph"

def checkpoint_conninfo(database_url: str) -> str:
    """The application's SQLAlchemy URL as a libpq URL whose sessions use the
    checkpoint schema.

    `postgresql+asyncpg://` is SQLAlchemy's spelling; libpq wants
    `postgresql://`. The schema is pinned with `options=-c search_path=...`,
    so the saver's unqualified table names resolve there and nowhere else."""
    parts = urlsplit(database_url)
    scheme = parts.scheme.split("+", 1)[0]
    if scheme not in ("postgresql", "postgres"):
        raise ValueError(f"not a Postgres URL: {scheme!r}")
    options = quote(f"-c search_path={CHECKPOINT_SCHEMA}", safe="")
    query = f"{parts.query}&options={options}" if parts.query else f"options={options}"
    return urlunsplit(("postgresql", parts.netloc, parts.path, query, parts.fragment))


async def _connect(database_url: str) -> AsyncConnection[dict[str, object]]:
    # The saver's own connection settings (see AsyncPostgresSaver.from_conn_string):
    # autocommit, because each checkpoint write is its own unit; no prepared
    # statements, so a pgbouncer in transaction mode cannot break it.
    return await AsyncConnection.connect(
        checkpoint_conninfo(database_url),
        autocommit=True, prepare_threshold=0, row_factory=dict_row,
    )


@asynccontextmanager
async def open_checkpointer(database_url: str) -> AsyncIterator[AsyncPostgresSaver]:
    """A checkpointer on one connection, for the duration of one task."""
    conn = await _connect(database_url)
    try:
        yield AsyncPostgresSaver(conn=conn)
    finally:
        await conn.close()


async def setup_checkpoints(database_url: str) -> None:
    """Create the schema and run the saver's own migrations. Idempotent --
    the deploy step runs it on every release."""
    conn = await AsyncConnection.connect(
        _base_conninfo(database_url), autocommit=True, prepare_threshold=0
    )
    try:
        await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{CHECKPOINT_SCHEMA}"')
    finally:
        await conn.close()
    async with open_checkpointer(database_url) as saver:
        await saver.setup()


async def checkpoints_ready(database_url: str) -> bool:
    """Whether `setup_checkpoints` has run: the schema and its migration
    table exist. A worker refuses to start a run without them, with an
    error naming the deploy step, instead of failing deep inside LangGraph."""
    conn = await AsyncConnection.connect(
        _base_conninfo(database_url), autocommit=True, prepare_threshold=0
    )
    try:
        cur = await conn.execute(
            "SELECT to_regclass(%s) IS NOT NULL", (f"{CHECKPOINT_SCHEMA}.checkpoint_migrations",)
        )
        row = await cur.fetchone()
        return bool(row and row[0])
    finally:
        await conn.close()


async def delete_threads(
    database_url: str, thread_ids: list[str], *, on_deleted: Callable[[], None] | None = None,
) -> None:
    """Delete every checkpoint of these threads (retention purge). `on_deleted` is
    called after each thread."""
    if not thread_ids:
        return
    async with open_checkpointer(database_url) as saver:
        for thread_id in thread_ids:
            await saver.adelete_thread(thread_id)
            if on_deleted is not None:
                on_deleted()


def _base_conninfo(database_url: str) -> str:
    parts = urlsplit(database_url)
    return urlunsplit(("postgresql", parts.netloc, parts.path, parts.query, parts.fragment))


def run_coroutine[T](coro: Coroutine[object, object, T]) -> T:
    """`asyncio.run`, on a loop psycopg's async driver can use.

    psycopg's async connections need a selector event loop; Windows defaults
    to the proactor loop, on which they refuse to connect. Production runs on
    Linux, where this is plain `asyncio.run`; the branch keeps the workers'
    entry points runnable on a Windows development machine too."""
    if sys.platform == "win32":
        return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(coro)
