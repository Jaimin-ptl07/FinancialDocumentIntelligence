"""Parsed artifacts are kept per process: a tool call used to download and
parse a Report's whole `structure`/`ocr` artifact (up to 16 MB, ~0.5 s on the
event loop) every time (measured 2026-12-24)."""

import asyncio
import json
from types import SimpleNamespace
from typing import cast

import pytest
from minio import Minio

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.infrastructure.storage.parsed_cache import ParsedArtifactCache
from fdi.modules.documents import RegistryRepository, read_artifact


class _Store(ArtifactStore):
    """Counts downloads; `gate` holds one open."""

    def __init__(self, cache: ParsedArtifactCache | None, bucket: str = "b") -> None:
        super().__init__(cast(Minio, object()), bucket, cache=cache)
        self.objects: dict[str, object] = {}
        self.reads: list[str] = []
        self.gate: asyncio.Event | None = None

    async def get_raw(self, key: str) -> bytes:
        self.reads.append(key)
        if self.gate is not None:
            await self.gate.wait()
        return json.dumps(self.objects[key]).encode()


async def test_a_second_read_of_the_same_version_downloads_nothing() -> None:
    store = _Store(ParsedArtifactCache(1_000))
    store.objects["k"] = {"n": 1}
    assert await store.get_artifact("k", "h1") == {"n": 1}
    assert await store.get_artifact("k", "h1") == {"n": 1}
    assert store.reads == ["k"]


async def test_an_artifact_rebuilt_under_the_same_key_is_read_again() -> None:
    """Deleting an artifact and re-dispatching its stage (the fix for bad
    semantic labels) writes new content under the same key."""
    store = _Store(ParsedArtifactCache(1_000))
    store.objects["k"] = {"label": "OTHER"}
    await store.get_artifact("k", "h1")
    store.objects["k"] = {"label": "NOTES"}
    assert await store.get_artifact("k", "h2") == {"label": "NOTES"}


async def test_the_cache_outlives_a_store_and_never_mixes_buckets() -> None:
    cache = ParsedArtifactCache(1_000)  # a worker builds a new store per run
    first, second, other = _Store(cache), _Store(cache), _Store(cache, bucket="c")
    first.objects["k"], other.objects["k"] = {"n": 1}, {"n": 2}
    await first.get_artifact("k", "h")
    assert await second.get_artifact("k", "h") == {"n": 1}
    assert second.reads == []
    assert await other.get_artifact("k", "h") == {"n": 2}


async def test_the_least_recently_used_goes_first_and_an_oversized_one_is_not_kept() -> None:
    store = _Store(ParsedArtifactCache(40))
    for key in ("a", "b", "c"):
        store.objects[key] = "x" * 13  # 15 bytes each: two fit
    store.objects["huge"] = "x" * 100
    await store.get_artifact("a", "h")
    await store.get_artifact("b", "h")
    await store.get_artifact("a", "h")
    await store.get_artifact("huge", "h")
    await store.get_artifact("c", "h")  # evicts b
    store.reads.clear()
    for key in ("a", "c", "b", "huge"):
        await store.get_artifact(key, "h")
    assert store.reads == ["b", "huge"]


async def test_parallel_readers_share_one_download_and_one_leaving_fails_nobody() -> None:
    """Three tasks of a run often read the same Report at once; one hitting
    its tool timeout must not cancel the others' read."""
    store = _Store(ParsedArtifactCache(1_000))
    store.objects["k"] = {"n": 1}
    store.gate = asyncio.Event()
    leaver, stayer = (asyncio.create_task(store.get_artifact("k", "h")) for _ in range(2))
    await asyncio.sleep(0.01)
    leaver.cancel()
    await asyncio.sleep(0.01)
    store.gate.set()
    assert await stayer == {"n": 1}
    assert store.reads == ["k"]
    with pytest.raises(asyncio.CancelledError):
        await leaver


async def test_a_failed_read_is_not_remembered() -> None:
    store = _Store(ParsedArtifactCache(1_000))
    with pytest.raises(KeyError):
        await store.get_artifact("k", "h")
    store.objects["k"] = {"n": 1}
    assert await store.get_artifact("k", "h") == {"n": 1}


@pytest.mark.parametrize("version", ["h", None])
async def test_without_a_cache_or_a_version_every_read_downloads(version: str | None) -> None:
    store = _Store(None if version else ParsedArtifactCache(1_000))
    store.objects["k"] = {"n": 1}
    await store.get_artifact("k", version)
    await store.get_artifact("k", version)
    assert store.reads == ["k", "k"]


async def test_only_a_reader_that_shares_gets_the_cached_object() -> None:
    """Other readers may change what they were given, so they get their own."""
    class _Repo:
        async def latest_completed_run(self, doc_id: str, stage: str) -> object:
            return SimpleNamespace(artifact_key="k", output_hash="h")

    repo = cast(RegistryRepository, _Repo())
    store = _Store(ParsedArtifactCache(1_000))
    store.objects["k"] = {"n": 1}
    shared = await read_artifact(repo, store, "d", "ocr", shared=True)
    assert await read_artifact(repo, store, "d", "ocr", shared=True) is shared
    assert await read_artifact(repo, store, "d", "ocr") is not shared


def test_the_worker_and_the_api_keep_one_cache_per_process() -> None:
    from fdi.infrastructure.storage.parsed_cache import process_cache

    assert process_cache() is process_cache()
