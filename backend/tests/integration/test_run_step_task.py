"""The `fdi.run_step` Celery task, which runs one queued step of a Report.

Split the same way SP-1's task tests were: the wrapper's contract (no
container, just `stub_fdi_env`) and the coroutine's contract (container-backed).
"""

import inspect
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from minio import Minio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.documents import RegistryRepository, close_open_steps, request_processing
from fdi.modules.documents.domain.keys import artifact_key, root_input_hash
from fdi.modules.documents.models import StageRun

# Registry R2: these reach fdi.workers.tasks' per-process registry resolver.
pytestmark = pytest.mark.usefixtures("reset_llm_registry")

BACKEND = Path(__file__).resolve().parents[2]

# Runs in a FRESH interpreter -- see test_run_step_task_is_registered_by_worker_boot_discovery.
_DISCOVERY_PROBE = """
from fdi.workers.app import app

assert "fdi.run_step" not in app.tasks, (
    "importing fdi.workers.app alone registered the task, so this probe cannot "
    "attribute registration to autodiscovery"
)
app.loader.import_default_modules()
print("REGISTERED" if "fdi.run_step" in app.tasks else "MISSING")
# One release longer: messages sent before steps were kept in Postgres (#216).
print("OLD-REGISTERED" if "fdi.run_stage" in app.tasks else "OLD-MISSING")
# T5: the API-job task rides the same module, so the same discovery must find it.
print("JOB-REGISTERED" if "fdi.run_job" in app.tasks else "JOB-MISSING")
"""


@pytest.fixture
def session_factory(migrated_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_session_factory(migrated_engine)


def test_run_step_task_is_not_a_coroutine_function(stub_fdi_env: None) -> None:
    """`@app.task` with `bind=False` stashes the plain function on `Task.run`, so
    assert on THAT, not on the Task instance itself (which is never a coroutine
    function regardless of how the underlying task was defined)."""
    from fdi.workers.tasks import run_step_task

    assert not inspect.iscoroutinefunction(run_step_task.run)


def test_run_step_task_is_registered_by_worker_boot_discovery(stub_fdi_env: None) -> None:
    """Deferring discovery must not quietly become never DOING it.

    test_celery_app.py::test_task_discovery_is_deferred_not_forced proves the
    `import_modules` signal has a listener, and its docstring claims more than that:
    "Verified that the task genuinely registers that way; deferring must not quietly
    become never, or we trade an ImportError for `Received unregistered task of type
    'fdi.ping_job'`." Nothing checked the registration half -- and until this module
    existed there was no task to check it against. A listener that runs and finds
    nothing is indistinguishable from one that works.

    That failure is total and silent AT BOOT: the worker starts clean, reports
    ready, and then rejects every message the API sends it.

    A SUBPROCESS is what makes this honest, not ceremony. Measured: once anything in
    the process has done `import fdi.workers.tasks` -- as every other test in this
    file does -- `fdi.run_step` is in `app.tasks` because the DECORATOR put it there,
    and an in-process assertion passes with autodiscovery entirely broken. The probe
    asserts the task is ABSENT before `import_default_modules()` so it cannot
    accidentally credit discovery for an import side-effect.
    """
    result = subprocess.run(
        [sys.executable, "-c", _DISCOVERY_PROBE],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=os.environ.copy(),  # stub_fdi_env put the six FDI_ vars here
        timeout=60,
    )
    detail = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert result.returncode == 0, f"the discovery probe did not run to completion.\n{detail}"
    assert "REGISTERED" in result.stdout, (
        "fdi.run_step is NOT registered after the worker's own boot-time discovery "
        f"path ran. Every message the API dispatches would be rejected with "
        f"'Received unregistered task of type fdi.run_step'.\n{detail}"
    )
    assert "OLD-REGISTERED" in result.stdout, detail
    assert "JOB-REGISTERED" in result.stdout, (
        "fdi.run_job is NOT registered by worker boot discovery -- every job "
        f"the expensive routes queue would be rejected.\n{detail}"
    )


class Broker:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def apply_async(self, args, kwargs, *, queue: str, time_limit: int) -> None:
        self.messages.append(args[0])


async def _request(session_factory, doc_id: str, stage: str) -> str:
    """Queue `stage`; the id of its step. Steps that repair what the later stages need
    may be queued beside it."""
    from fdi.workers.tasks import REGISTRY, DagResolver

    async with session_factory() as s:
        run = await request_processing(s, DagResolver(REGISTRY.all()), doc_id=doc_id,
                                       from_stage=stage, correlation_id="c1")
        await s.commit()
        for step_id in run.step_ids:
            step = await s.get(StageRun, step_id)
            if step is not None and step.stage_name == stage:
                return step_id
    raise AssertionError(f"{stage} was not queued")


@pytest.mark.integration
async def test_run_step_async_round_trip(
    stub_fdi_env: None,
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: Minio,
    postgres_url: str,
) -> None:
    from fdi.workers.tasks import _run_step_async

    async with session_factory() as s:  # other tests share the limit
        await close_open_steps(s)
        await s.commit()
    # Document.id is String(36) -- a bare uuid4() string is exactly 36 chars;
    # a prefixed one (e.g. f"doc-{uuid.uuid4()}") overflows the column.
    doc_id = str(uuid.uuid4())
    async with session_factory() as s:
        await RegistryRepository(s).create_document(doc_id)
        await s.commit()

    other = str(uuid.uuid4())
    async with session_factory() as s:
        await RegistryRepository(s).create_document(other)
        await s.commit()
    step_id, next_id = [await _request(session_factory, d, "ping") for d in (doc_id, other)]
    broker = Broker()
    for _ in range(2):  # the broker may deliver it twice
        await _run_step_async(step_id, db_url=postgres_url, client=minio_client,
                              store_bucket="test-artifacts", sender=broker)
    assert broker.messages == [next_id], "the worker sends what is due"

    async with session_factory() as s:
        run = await RegistryRepository(s).latest_run(doc_id, "ping")
    assert run is not None and run.status == "done"

    from fdi.infrastructure.storage.artifact_store import ArtifactStore

    store = ArtifactStore(minio_client, bucket="test-artifacts")
    key = artifact_key(doc_id, "ping", 1, root_input_hash(None))
    assert await store.exists(key)


@pytest.mark.integration
async def test_a_step_that_cannot_reach_the_store_is_tried_later_and_says_why(
    stub_fdi_env: None, session_factory, postgres_url: str
) -> None:
    from fdi.workers.tasks import _run_step_async

    class NoMinio:
        def bucket_exists(self, bucket: str) -> bool:
            raise ConnectionRefusedError("no MinIO")

    doc_id = str(uuid.uuid4())
    async with session_factory() as s:
        await RegistryRepository(s).create_document(doc_id)
        await s.commit()
    with pytest.raises(ConnectionRefusedError):
        await _run_step_async(await _request(session_factory, doc_id, "ping"),
                              db_url=postgres_url, client=NoMinio(), sender=Broker())
    async with session_factory() as s:
        first, second = await s.scalars(select(StageRun).where(StageRun.doc_id == doc_id)
                                        .order_by(StageRun.created_at))
    assert (first.status, first.error_kind) == ("failed", "unavailable")
    assert "no MinIO" in first.error
    assert (second.status, second.attempt) == ("queued", 2)


@pytest.mark.integration
@pytest.mark.parametrize("killed", [False, True])
async def test_completing_the_issuer_stage_files_the_report_under_its_company(
    stub_fdi_env: None,
    killed: bool,
    monkeypatch: pytest.MonkeyPatch,
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: Minio,
    postgres_url: str,
) -> None:
    """The worker resolves the Report against the company registry as soon as
    the issuer stage completes -- stages have no Postgres access, so the
    linking is the task's job, not the stage's. If it was `killed` in between, its
    message comes again and the Report is filed then."""
    from fdi.infrastructure.storage.artifact_store import ArtifactStore
    from fdi.modules.companies import CompanyRegistry
    from fdi.workers import tasks

    store = ArtifactStore(minio_client, bucket="test-artifacts")
    await store.ensure_bucket()
    n = uuid.uuid4().int
    cin = f"L{n % 10**5:05d}KA2001PLC{(n // 10**5) % 10**6:06d}"
    doc_id = str(uuid.uuid4())
    upstream = {
        "ast": {"sections": [{"heading": "Notice", "paragraphs": [
            f"Gamma Mills Limited CIN: {cin} Registered Office: Bengaluru"
        ]}]},
        "provenance": {"node_provenance": [
            {"node_id": "s0", "page": 2}, {"node_id": "s0p0", "page": 2}
        ]},
    }
    async with session_factory() as s:
        repo = RegistryRepository(s)
        await repo.create_document(doc_id)
        for stage, body in upstream.items():
            run_id = str(uuid.uuid4())
            key = f"test/{doc_id}/{stage}.json"
            await store.put_json(key, body)
            await repo.start_run(run_id, doc_id, stage, 1, stage, "c1")
            await repo.finish_run(run_id, stage, key)
        await s.commit()

    step_id = await _request(session_factory, doc_id, "issuer")

    async def deliver() -> None:
        await tasks._run_step_async(step_id, db_url=postgres_url, client=minio_client,
                                    store_bucket="test-artifacts", sender=Broker())

    async def nothing(*_: object) -> None: ...

    if killed:
        with monkeypatch.context() as m:
            m.setattr(tasks, "_after_step", nothing)
            await deliver()
        async with session_factory() as s:
            companies = await CompanyRegistry(s, store).list_companies()
        assert cin not in [c.cin for c in companies]
    await deliver()

    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        (company,) = [c for c in await registry.list_companies() if c.cin == cin]
        reports = await registry.company_reports(company.id)
    assert company.name == "Gamma Mills Limited"
    assert [r.doc_id for r in reports] == [doc_id]


@pytest.mark.integration
async def test_facts_are_not_projected_while_the_reasoning_is_being_rebuilt(
    stub_fdi_env: None,
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: Minio,
    postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#175: with `fog_mapping` still to be rebuilt from a new `fog_objects`, a step
    that would project the facts must not publish them from the old mapping and the
    new objects. The `fog_reason` that follows does."""
    from types import SimpleNamespace

    from fdi.infrastructure.storage.artifact_store import ArtifactStore
    from fdi.workers import tasks

    projected: list[str] = []

    async def fake_project(*, doc_id: str, **_: object) -> object:
        projected.append(doc_id)
        return SimpleNamespace(status="projected", reason="", observations=0)

    monkeypatch.setattr(tasks, "project_document", fake_project)
    store = ArtifactStore(minio_client, bucket="test-artifacts")
    await store.ensure_bucket()
    doc_id = str(uuid.uuid4())

    async def seed(stage: str) -> None:
        run_id = str(uuid.uuid4())
        key = f"test/{doc_id}/{stage}-{run_id}.json"
        await store.put_json(key, {"doc_id": doc_id, "bases": {}})
        async with session_factory() as s:
            repo = RegistryRepository(s)
            await repo.start_run(run_id, doc_id, stage, 1, run_id, "c1")
            await repo.finish_run(run_id, run_id, key)
            await s.commit()

    async def reasoning_has_run() -> None:
        async with tasks.task_runtime(db_url=postgres_url, client=minio_client,
                                      store_bucket="test-artifacts") as rt:
            await tasks._after_step("fog_reason", doc_id, rt, {},
                                    tasks.DagResolver(tasks.REGISTRY.all()))

    async with session_factory() as s:
        await RegistryRepository(s).create_document(doc_id)
        await s.commit()
    await seed("fog_objects")
    await seed("fog_mapping")
    await seed("fog_reason")
    await reasoning_has_run()
    assert projected == [doc_id]

    await seed("fog_objects")  # rebuilt; `fog_mapping` is still to come
    await reasoning_has_run()
    assert projected == [doc_id]

    await seed("fog_mapping")
    await seed("fog_reason")
    await reasoning_has_run()
    assert projected == [doc_id, doc_id]
