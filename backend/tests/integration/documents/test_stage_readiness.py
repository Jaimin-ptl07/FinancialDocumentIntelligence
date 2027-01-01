"""#175: a stage runs only from current dependencies, and never misses its turn.

`Worker` plays the Celery worker over the real `run_stage`, Postgres and MinIO:
it holds the outstanding deliveries, so a test picks the order they arrive in and
an empty queue means nothing will ever run again."""

import asyncio
import random
import uuid
from collections.abc import Mapping

import pytest
import sqlalchemy

import fdi.workers.composition  # noqa: F401 - registers every module's stages
from fdi.infrastructure.db.engine import make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents import REGISTRY, DagResolver, RegistryRepository, StageContext
from fdi.modules.documents.models import StageRun
from fdi.modules.documents.pipeline.registry import StageRegistry
from tests.support.run_stage import run_stage, try_claim_artifact

pytestmark = pytest.mark.integration


@pytest.fixture
def session_factory(migrated_engine):
    return make_session_factory(migrated_engine)


@pytest.fixture
async def store(minio_client) -> ArtifactStore:
    s = ArtifactStore(minio_client, bucket="test-artifacts")
    await s.ensure_bucket()
    return s


class _Stage:
    """Its body is its salt plus every dependency's body, so an artifact shows
    exactly what it was built from. `material` stands for a prompt pin."""

    def __init__(self, name: str, deps: tuple[str, ...] = (), version: int = 1) -> None:
        self.name, self.deps, self.version = name, deps, version
        self.salt = "1"
        self.material = ""
        self.fails = False
        self.calls = 0
        self.delay = 0.0
        self.before_read = None

    async def run(self, ctx: StageContext) -> object:
        self.calls += 1
        if self.before_read is not None:
            await self.before_read()
        built = {d: await ctx.read(d) for d in self.deps}
        await asyncio.sleep(self.delay)
        if self.fails:
            raise RuntimeError(f"{self.name} failed")
        return {"made": f"{self.name}/{self.salt}/{self.material}/v{self.version}", "from": built}

    def key_material(self, services: Mapping[str, object]) -> str:
        return self.material


class Worker:
    def __init__(self, session_factory, store, stages: list[_Stage]) -> None:
        self.sf, self.store = session_factory, store
        self.stages = {s.name: s for s in stages}
        self.registry = StageRegistry()
        for s in stages:
            self.registry.register(s)
        self.resolver = DagResolver(self.registry.all())
        self.doc = str(uuid.uuid4())
        self.queue: list[str] = []

    async def create(self) -> "Worker":
        async with self.sf() as s:
            await RegistryRepository(s).create_document(self.doc)
            await s.commit()
        return self

    async def deliver(self, stage: str, *, requested: bool = False) -> list[str]:
        """One delivery; what it dispatches joins the queue."""
        if stage in self.queue:
            self.queue.remove(stage)
        out = await asyncio.wait_for(run_stage(
            doc_id=self.doc, stage_name=stage, run_id=str(uuid.uuid4()), correlation_id="c",
            session_factory=self.sf, store=self.store, registry=self.registry,
            resolver=self.resolver, **({"requested": True} if requested else {}),
        ), timeout=60)
        self.queue.extend(out)
        return out

    async def drain(self) -> None:
        while self.queue:
            await self.deliver(self.queue[0])

    async def wave(self, stage: str) -> None:
        await self.deliver(stage)
        await self.drain()

    async def request(self, stage: str) -> None:
        await self.deliver(stage, requested=True)
        await self.drain()

    async def body(self, stage: str) -> dict:
        async with self.sf() as s:
            run = await RegistryRepository(s).latest_completed_run(self.doc, stage)
        assert run is not None
        return await self.store.get_json(run.artifact_key)

    async def assert_current(self) -> None:
        """Every artifact is built from the artifacts its dependencies hold now."""
        for name, stage in self.stages.items():
            assert (await self.body(name))["from"] == {d: await self.body(d) for d in stage.deps}

    async def runs(self, stage: str) -> list[str]:
        async with self.sf() as s:
            return list((await s.execute(
                sqlalchemy.select(StageRun.status)
                .where(StageRun.doc_id == self.doc, StageRun.stage_name == stage)
                .order_by(StageRun.created_at))).scalars())


@pytest.fixture
async def fog(session_factory, store) -> Worker:
    """The FOG tail of the real DAG, processed once."""
    w = await Worker(session_factory, store, [
        _Stage("ocr"), _Stage("fog_objects", ("ocr",)),
        _Stage("fog_mapping", ("fog_objects",)),
        _Stage("fog_reason", ("fog_mapping", "fog_objects")),
    ]).create()
    await w.wave("ocr")
    await w.assert_current()
    return w


async def test_fog_reason_waits_for_the_mapping_being_rebuilt(fog: Worker) -> None:
    """The live ordering: `fog_objects` finishes and dispatches both, and
    `fog_reason` is delivered while the old `fog_mapping` is the latest done."""
    before = fog.stages["fog_reason"].calls
    fog.stages["fog_objects"].salt, fog.stages["fog_objects"].version = "2", 2
    assert await fog.deliver("fog_objects") == ["fog_mapping", "fog_reason"]

    assert await fog.deliver("fog_reason") == []
    assert fog.stages["fog_reason"].calls == before, "ran on the stale fog_mapping"

    assert await fog.deliver("fog_mapping") == ["fog_reason"]
    await fog.deliver("fog_reason")
    assert fog.stages["fog_reason"].calls == before + 1
    await fog.assert_current()


@pytest.mark.parametrize("change", ["version", "material"])
async def test_it_waits_when_only_the_mapping_itself_changed(fog: Worker, change: str) -> None:
    """`fog_objects` is a cache hit with the same output; the stale part is the
    mapping's version, or a pin no other stage can recompute."""
    before, rows = fog.stages["fog_reason"].calls, await fog.runs("fog_reason")
    setattr(fog.stages["fog_mapping"], change, {"version": 2, "material": "prompt-v2"}[change])
    await fog.deliver("fog_objects")
    await fog.deliver("fog_reason")
    assert await fog.runs("fog_reason") == rows, "ran again on the old fog_mapping"
    await fog.drain()
    assert fog.stages["fog_reason"].calls == before + 1
    await fog.assert_current()


async def test_a_transitively_stale_dependency_is_waited_for(session_factory, store) -> None:
    """`d` depends on `c` and `a`; `c` looks untouched while `b` above it is stale."""
    w = await Worker(session_factory, store, [
        _Stage("a"), _Stage("b", ("a",)), _Stage("c", ("b",)), _Stage("d", ("a", "c")),
    ]).create()
    await w.wave("a")
    before = w.stages["d"].calls
    w.stages["a"].salt, w.stages["a"].version = "2", 2
    await w.deliver("a")
    await w.deliver("d")
    assert w.stages["d"].calls == before
    await w.drain()
    assert w.stages["d"].calls == before + 1
    await w.assert_current()


async def test_a_cache_hit_wave_reaches_every_stage_without_rebuilding(fog: Worker) -> None:
    calls = {n: s.calls for n, s in fog.stages.items()}
    await fog.wave("ocr")
    assert {n: s.calls for n, s in fog.stages.items()} == calls
    await fog.assert_current()


async def test_a_failed_dependency_holds_its_dependant_until_it_succeeds(fog: Worker) -> None:
    before = fog.stages["fog_reason"].calls
    fog.stages["fog_objects"].salt, fog.stages["fog_objects"].version = "2", 2
    fog.stages["fog_mapping"].fails = True
    await fog.deliver("fog_objects")
    with pytest.raises(RuntimeError):
        await fog.deliver("fog_mapping")
    await fog.drain()
    assert fog.stages["fog_reason"].calls == before
    assert (await fog.runs("fog_mapping"))[-1] == "failed", "the wait must have a visible cause"

    fog.stages["fog_mapping"].fails = False
    await fog.request("fog_mapping")
    await fog.assert_current()


async def test_requesting_the_dependant_reruns_the_dependency_that_failed(fog: Worker) -> None:
    """`reprocess?from=fog_reason` after that failure: nothing outstanding would
    ever rebuild `fog_mapping`, so the request must."""
    fog.stages["fog_objects"].salt, fog.stages["fog_objects"].version = "2", 2
    fog.stages["fog_mapping"].fails = True
    await fog.deliver("fog_objects")
    with pytest.raises(RuntimeError):
        await fog.deliver("fog_mapping")
    await fog.drain()

    fog.stages["fog_mapping"].fails = False
    await fog.request("fog_reason")
    await fog.assert_current()


async def test_a_partial_reprocess_ignores_an_upstream_version_bump(fog: Worker) -> None:
    fog.stages["fog_objects"].version = 2  # deployed, not reprocessed
    fog.stages["fog_reason"].version = 2
    objects, reason = fog.stages["fog_objects"].calls, fog.stages["fog_reason"].calls
    await fog.request("fog_mapping")
    assert fog.stages["fog_reason"].calls == reason + 1
    assert fog.stages["fog_objects"].calls == objects


async def test_it_reads_the_artifacts_it_was_keyed_on(fog: Worker) -> None:
    """`fog_mapping` finishes again between `fog_reason`'s check and its read."""
    reason, mapping = fog.stages["fog_reason"], fog.stages["fog_mapping"]
    old = await fog.body("fog_mapping")

    async def rebuild_mapping() -> None:
        reason.before_read = None
        mapping.salt, mapping.version = "2", 2
        await fog.deliver("fog_mapping")

    reason.version, reason.before_read = 2, rebuild_mapping
    await fog.deliver("fog_reason")
    assert (await fog.body("fog_reason"))["from"]["fog_mapping"] == old
    await fog.drain()
    await fog.assert_current()


async def test_a_duplicate_exits_only_while_its_twin_is_still_running(
    fog: Worker, session_factory
) -> None:
    """The twin has recorded its result but not yet let go of the claim. Exiting
    then would leave the redelivery unrecorded and its dependants waiting."""
    async with session_factory() as s:
        done = await RegistryRepository(s).latest_completed_run(fog.doc, "fog_mapping")
    async with session_factory() as holder:
        assert await try_claim_artifact(holder, done.artifact_key)
        duplicate = asyncio.create_task(fog.deliver("fog_mapping"))
        await asyncio.sleep(0.5)
        assert not duplicate.done()
    assert await duplicate == ["fog_reason"]


@pytest.mark.parametrize("seed", range(4))
async def test_overlapping_waves_on_the_real_dag_always_settle(
    session_factory, store, seed: int
) -> None:
    """The real topology, five concurrent workers, duplicated and shuffled
    deliveries, and inputs changing mid-wave: once nothing is outstanding,
    every stage has run and every artifact is built from current ones."""
    rng = random.Random(seed)
    w = await Worker(session_factory, store, [
        _Stage(n, s.deps) for n, s in REGISTRY.all().items() if n != "ping"
    ]).create()
    for s in w.stages.values():
        s.delay = rng.uniform(0, 0.03)
    changes = iter(["ocr", "structure", "fog_objects", "semantic"])
    w.queue = ["ocr"]
    busy: set[asyncio.Task] = set()
    delivered = 0
    while w.queue or busy:
        while w.queue and len(busy) < 5:
            nxt = w.queue.pop(rng.randrange(len(w.queue)))
            if rng.random() < 0.15:
                w.queue.append(nxt)  # delivered twice
            busy.add(asyncio.create_task(w.deliver(nxt)))
            delivered += 1
            if delivered % 25 == 0 and (name := next(changes, None)) is not None:
                w.stages[name].salt, w.stages[name].version = "2", 2
                w.queue.append(name)
        done, busy = await asyncio.wait(busy, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            t.result()
    await w.assert_current()


async def test_a_first_upload_builds_each_stage_once(session_factory, store) -> None:
    """The real topology on one worker. A fan-in stage still records a run per
    delivery that arrives after it is current (one upload showed fog_reason 8
    times and fog_mapping 4), but those are cache hits: no body, no model call."""
    w = await Worker(session_factory, store, [
        _Stage(n, s.deps) for n, s in REGISTRY.all().items() if n != "ping"
    ]).create()
    await w.wave("ocr")
    assert {n: s.calls for n, s in w.stages.items()} == dict.fromkeys(w.stages, 1)
    assert len(await w.runs("fog_mapping")) > 1
    await w.assert_current()
