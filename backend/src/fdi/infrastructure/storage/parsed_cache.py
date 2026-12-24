"""Parsed artifacts, kept in memory for the life of a process.

Reading one page or table of a Report means its whole `ocr` or `structure`
artifact (up to 16 MB, about 0.5 s to parse, on the event loop). Agent tools
read the same few Reports over and over, so the parsed bodies are kept: least
recently used out first, bounded by their size as stored JSON. Parsed, a body
takes up to 5 times that in memory, per worker process.

A cached body is SHARED by every reader: it must never be changed.
"""

import asyncio
import json
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from functools import cache
from typing import Any, Final

# About 240 MB parsed: the heavy artifacts of two or three large Reports.
PROCESS_CACHE_BYTES: Final = 48_000_000

Key = tuple[str, str, str]  # bucket, artifact key, output hash


class ParsedArtifactCache:
    def __init__(self, max_bytes: int) -> None:
        self._max = max_bytes
        self._size = 0
        self._entries: OrderedDict[Key, tuple[Any, int]] = OrderedDict()
        self._loading: dict[Key, asyncio.Task[Any]] = {}

    async def get(self, key: Key, read: Callable[[], Awaitable[bytes]]) -> Any:
        """The parsed body for `key`, downloaded by `read` on a miss.
        Concurrent misses share one download, on a task of its own: a reader
        that is cancelled (its tool timed out) leaves it running for the rest."""
        entry = self._entries.get(key)
        if entry is not None:
            self._entries.move_to_end(key)
            return entry[0]
        task = self._loading.get(key)
        if task is None or task.get_loop() is not asyncio.get_running_loop():
            task = asyncio.create_task(self._load(key, read))
            self._loading[key] = task
        return await asyncio.shield(task)

    async def _load(self, key: Key, read: Callable[[], Awaitable[bytes]]) -> Any:
        try:
            raw = await read()
            body = json.loads(raw)
            self._keep(key, body, len(raw))
            return body
        finally:
            if self._loading.get(key) is asyncio.current_task():
                del self._loading[key]

    def _keep(self, key: Key, body: Any, size: int) -> None:
        if size > self._max or key in self._entries:
            return
        self._entries[key] = (body, size)
        self._size += size
        while self._size > self._max:
            _, (_, freed) = self._entries.popitem(last=False)
            self._size -= freed


@cache
def process_cache() -> ParsedArtifactCache:
    """This process's cache: a worker builds a new store for every run, and
    each run gets its own event loop."""
    return ParsedArtifactCache(PROCESS_CACHE_BYTES)
