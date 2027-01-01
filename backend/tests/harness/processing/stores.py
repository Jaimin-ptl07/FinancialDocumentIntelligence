"""What a cluster's Postgres, MinIO and RabbitMQ hold, read from the host.

`Unreadable` is raised when one of them does not answer: a scenario that cannot
look must not conclude anything.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

import asyncpg
import httpx
from minio import Minio
from minio.error import S3Error

from tests.harness.processing.waiting import Queue, Unreadable

# fdi.core.config's default for FDI_S3_BUCKET.
_BUCKET = "artifacts"
_QUEUE = "celery"
# Those of the two lanes (`FDI_SPLIT_LANES`). A worker that reads one declares it.
LANE_QUEUES = ("fdi.azure", "fdi.steps")
# For a connection from the host to a container that is up; see find_connection.
CONNECT_SECONDS = 120.0

logger = logging.getLogger(__name__)

# (host, port) at which the host reaches a service's port.
AddressOf = Callable[[str, int], tuple[str, int]]

# What makes two rows of a table say the same thing twice about one Report ($1).
# A figure stored under two Companies is a duplicate too, so `company_id` is no part.
_REPEATS = {
    "financial_fact": """
        SELECT f.concept, f.fiscal_year, f.basis
        FROM financial_fact f JOIN financial_observation o ON o.id = f.selected_observation_id
        WHERE o.doc_id = $1 GROUP BY 1, 2, 3 HAVING count(*) > 1""",
}


class Stores:
    def __init__(self, address_of: AddressOf) -> None:
        self._address_of = address_of

    # --- Postgres -------------------------------------------------------------

    async def connect(self) -> asyncpg.Connection:
        """A connection of a scenario's own, to hold a lock with."""
        # The lookup asks Docker, which blocks.
        host, port = await asyncio.to_thread(self._address_of, "postgres", 5432)
        return await asyncpg.connect(host=host, port=port, user="fdi", password="fdi",
                                     database="fdi", timeout=5)

    async def query(self, sql: str, *arguments: object) -> list[dict[str, object]]:
        """One attempt: for a caller that expects Postgres to be down."""
        connection = await self.connect()
        try:
            rows = await connection.fetch(sql, *arguments, timeout=5)
        finally:
            await connection.close(timeout=5)
        return [dict(row) for row in rows]

    async def rows(self, sql: str, *arguments: object) -> list[dict[str, object]]:
        return await _persist("Postgres", lambda: self.query(sql, *arguments))

    async def now(self) -> datetime:
        """By the clock that dates the steps."""
        [row] = await self.rows("SELECT clock_timestamp() AS now")
        now = row["now"]
        assert isinstance(now, datetime)
        return now

    async def steps(self, doc_id: str) -> list[dict[str, object]]:
        """The Report's `stage_run` rows, oldest first."""
        return await self.rows(
            "SELECT * FROM stage_run WHERE doc_id = $1 ORDER BY created_at, id", doc_id)

    async def open_runs(self, doc_id: str) -> int:
        """How many Processing runs of the Report have not ended."""
        [row] = await self.rows("SELECT count(*) AS n FROM processing_run "
                                "WHERE doc_id = $1 AND finished_at IS NULL", doc_id)
        return int(str(row["n"]))

    async def run_outcome(self, doc_id: str) -> str | None:
        """How the Report's latest Processing run ended; None if it has not."""
        runs = await self.rows("SELECT outcome FROM processing_run WHERE doc_id = $1 "
                               "ORDER BY requested_at DESC LIMIT 1", doc_id)
        return str(runs[0]["outcome"]) if runs and runs[0]["outcome"] else None

    async def count(self, table: str, **where: str) -> int:
        """Rows of `table` whose columns have these values."""
        conditions = " AND ".join(f"{column} = ${i}" for i, column in enumerate(where, start=1))
        [row] = await self.rows(
            f"SELECT count(*) AS n FROM {table} WHERE {conditions or 'true'}", *where.values())
        return int(str(row["n"]))

    async def duplicates(self, table: str, doc_id: str) -> int:
        """How many things `table` says twice about the Report."""
        return len(await self.rows(_REPEATS[table], doc_id))

    async def forget_reports(self) -> None:
        """Delete every Report and all that refers to one, so no work is left for the
        workers, wherever it is recorded, and what the last scenario taught them about the
        services. Not the product's way, which a scenario tests."""
        await self.rows("TRUNCATE document, service_health CASCADE")

    # --- MinIO ----------------------------------------------------------------

    async def chunk_ids(self, doc_id: str) -> set[str]:
        """The chunks of the Report's latest split, or none if it has none."""
        body = await self.result(doc_id, "chunks")
        return {chunk["chunk_id"] for chunk in body["chunks"]} if body else set()

    async def result(self, doc_id: str, step: str) -> Any:
        """What the latest finished run of `step` stored; None if it never finished."""
        done = [s for s in await self.steps(doc_id)
                if s["stage_name"] == step and s["status"] == "done"]
        return json.loads(await self._object(str(done[-1]["artifact_key"]))) if done else None

    async def objects(self, prefix: str) -> set[str]:
        def listing(store: Minio) -> set[str]:
            return {str(o.object_name)
                    for o in store.list_objects(_BUCKET, prefix=prefix, recursive=True)}

        return await self._minio(listing)

    async def stored_at(self, key: str) -> datetime:
        """When the object was last written."""
        def look(store: Minio) -> datetime:
            written = store.stat_object(_BUCKET, key).last_modified
            assert written is not None
            return written

        return await self._minio(look)

    async def delete_object(self, key: str) -> None:
        await self._minio(lambda store: store.remove_object(_BUCKET, key))

    async def _object(self, key: str) -> bytes:
        def read(store: Minio) -> bytes:
            response = store.get_object(_BUCKET, key)
            try:
                return bytes(response.read())
            finally:
                response.close()
                response.release_conn()

        return await self._minio(read)

    async def _minio[T](self, work: Callable[[Minio], T]) -> T:
        def once() -> T:
            host, port = self._address_of("minio", 9000)
            return work(Minio(f"{host}:{port}", "minioadmin", "minioadmin", secure=False))

        try:
            return await _persist("MinIO", lambda: asyncio.to_thread(once))
        except S3Error as exc:  # it answered, and refused
            raise Unreadable(f"MinIO refused: {exc}") from exc

    # --- RabbitMQ, through its management API ---------------------------------

    async def queue(self) -> Queue:
        return await _persist("RabbitMQ", self._queue)

    async def queue_if_known(self) -> Queue | None:
        """One attempt: None while RabbitMQ does not say."""
        try:
            return await self._queue()
        except (OSError, httpx.HTTPError):
            return None

    async def _queue(self) -> Queue:
        """Every queue that steps may be in, as one. A lane's that nobody declared is empty."""
        found = [await self._totals(_QUEUE)]
        for lane in LANE_QUEUES:
            try:
                found.append(await self._totals(lane))
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != httpx.codes.NOT_FOUND:
                    raise
        return Queue(sum(q.waiting for q in found), sum(q.held for q in found))

    async def _totals(self, queue: str) -> Queue:
        # Without statistics, which are seconds old; the totals are not.
        body = await self._rabbitmq(
            "GET", f"queues/%2F/{queue}?disable_stats=true&enable_queue_totals=true")
        assert isinstance(body, dict)
        return Queue(body["messages_ready"], body["messages_unacknowledged"])

    async def repeat_message(self, times: int) -> None:
        """Deliver the message waiting for a pipeline worker `times` more times."""
        [message] = await self._rabbitmq(
            "POST", f"queues/%2F/{_QUEUE}/get",
            {"count": 1, "ackmode": "ack_requeue_true", "encoding": "base64"})
        for _ in range(times):
            sent = await self._rabbitmq("POST", "exchanges/%2F/amq.default/publish", {
                "properties": message["properties"], "routing_key": _QUEUE,
                "payload": message["payload"], "payload_encoding": "base64"})
            if sent != {"routed": True}:
                raise RuntimeError(f"RabbitMQ did not take the copy: {sent}")

    async def _rabbitmq(self, method: str, path: str, body: object = None) -> object:
        host, port = await asyncio.to_thread(self._address_of, "rabbitmq", 15672)
        async with httpx.AsyncClient(auth=("fdi", "fdi"), timeout=5) as client:
            response = await client.request(
                method, f"http://{host}:{port}/api/{path}", json=body)
        response.raise_for_status()
        return response.json()


async def _persist[T](what: str, read: Callable[[], Awaitable[T]]) -> T:
    """Docker Desktop loses some connections from the host while it is busy, so a
    lost one is tried again."""
    lost: tuple[type[Exception], ...] = (
        OSError, httpx.HTTPError, asyncpg.PostgresConnectionError, asyncpg.InterfaceError,
        asyncpg.CannotConnectNowError)
    deadline = time.monotonic() + CONNECT_SECONDS
    while True:
        try:
            return await read()
        except lost as exc:  # TimeoutError is an OSError
            if time.monotonic() > deadline:
                raise Unreadable(f"{what} cannot be read: {exc!r}") from exc
            logger.warning("reading %s failed, trying again: %r", what, exc)
            await asyncio.sleep(1)


