"""The `fdi.run_step` Celery task, which runs one queued step of a Report.

Split the same way SP-1's task tests were: the wrapper's contract (no
container, just `stub_fdi_env`) and the coroutine's contract (container-backed).
"""

import inspect
import os
import subprocess
import sys
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from minio import Minio
from minio.error import S3Error
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from urllib3.exceptions import MaxRetryError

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


async def _request(session_factory, doc_id: str, stage: str,
                   only: set[str] | None = None) -> str:
    """Queue `stage`; the id of its step. Steps that repair what the later stages need
    may be queued beside it."""
    from fdi.workers.tasks import REGISTRY, DagResolver

    async with session_factory() as s:
        run = await request_processing(s, DagResolver(REGISTRY.all()), doc_id=doc_id,
                                       from_stage=stage, correlation_id="c1", only=only)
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
        [step] = await s.scalars(select(StageRun).where(StageRun.doc_id == doc_id))
    assert (step.status, step.attempt, step.dispatched_at) == ("queued", 1, None)
    assert "no MinIO" in step.error


async def _figures_step(
    answers: list[object], session_factory, minio_client: Minio, postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, Callable[[], Awaitable[None]]]:
    """A `fog_reason` step that is due, and how to deliver it. Each time the taxonomy is
    read, the next of `answers` comes."""
    from fdi.infrastructure.storage.artifact_store import ArtifactStore
    from fdi.workers import tasks

    async def load_schema(**_: object) -> tuple[object, str]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer, "store"

    monkeypatch.setattr(tasks, "load_schema", load_schema)
    store = ArtifactStore(minio_client, bucket="test-artifacts")
    await store.ensure_bucket()
    doc_id = str(uuid.uuid4())
    async with session_factory() as s:
        await close_open_steps(s)  # other tests share the limit
        repo = RegistryRepository(s)
        await repo.create_document(doc_id)
        for stage in ("fog_objects", "fog_mapping"):
            run_id, key = str(uuid.uuid4()), f"test/{doc_id}/{stage}.json"
            await store.put_json(key, {"doc_id": doc_id, "bases": {}})
            await repo.start_run(run_id, doc_id, stage, 1, stage, "c1")
            await repo.finish_run(run_id, stage, key)
        await s.commit()
    step_id = await _request(session_factory, doc_id, "fog_reason", only={"fog_reason"})

    async def deliver() -> None:
        await tasks._run_step_async(step_id, db_url=postgres_url, client=minio_client,
                                    store_bucket="test-artifacts", sender=Broker())

    return step_id, deliver


@pytest.mark.integration
async def test_figures_wait_for_a_taxonomy_that_cannot_be_read_just_now(
    stub_fdi_env: None, session_factory, minio_client: Minio, postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It fails once: the step is still to be done, with every attempt left, and is then
    done with the taxonomy."""
    answers: list[object] = [
        MaxRetryError(None, "/test-artifacts"), {"modules": []}]  # type: ignore[arg-type]
    step_id, deliver = await _figures_step(
        answers, session_factory, minio_client, postgres_url, monkeypatch)
    with pytest.raises(MaxRetryError):
        await deliver()
    async with session_factory() as s:
        step = await s.get(StageRun, step_id)
        assert step is not None
        assert (step.status, step.attempt, step.started_at) == ("queued", 1, None)
        assert "MaxRetryError" in (step.error or "")
        step.available_at = func.now()
        await s.commit()
    await deliver()
    async with session_factory() as s:
        step = await s.get(StageRun, step_id)
        assert step is not None and step.status == "done", step
    assert answers == []


@pytest.mark.integration
async def test_figures_stop_when_the_taxonomy_is_refused(
    stub_fdi_env: None, session_factory, minio_client: Minio, postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing would end a wait for it. It is not tried again, and no empty result of the
    step is stored."""
    refused = S3Error(SimpleNamespace(status=403), "AccessDenied", "", "",  # type: ignore[arg-type]
                      "", "", object_name="schema.json")
    step_id, deliver = await _figures_step(
        [refused], session_factory, minio_client, postgres_url, monkeypatch)
    await deliver()
    async with session_factory() as s:
        step = await s.get(StageRun, step_id)
        assert step is not None
        steps = list(await s.scalars(select(StageRun).where(
            StageRun.doc_id == step.doc_id, StageRun.stage_name == "fog_reason")))
    assert [(x.status, x.attempt, x.error_kind, x.artifact_key) for x in steps] == [
        ("failed", 1, "refused", None)]
    assert "AccessDenied" in (steps[0].error or "")


@pytest.mark.integration
async def test_completing_the_issuer_stage_files_the_report_under_its_company(
    stub_fdi_env: None,
    session_factory: async_sessionmaker[AsyncSession],
    minio_client: Minio,
    postgres_url: str,
) -> None:
    """The issuer step makes the `company_link` step due and sends it, and a worker
    that runs it as it runs every other files the Report."""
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

    async with session_factory() as s:  # other tests share the limit
        await close_open_steps(s)
        await s.commit()
    step_id, broker = await _request(
        session_factory, doc_id, "issuer", only={"issuer", "company_link"}), Broker()

    async def deliver(step_id: str) -> None:
        await tasks._run_step_async(step_id, db_url=postgres_url, client=minio_client,
                                    store_bucket="test-artifacts", sender=broker)

    await deliver(step_id)
    [link_id] = broker.messages
    await deliver(link_id)
    assert broker.messages == [link_id]

    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        (company,) = [c for c in await registry.list_companies() if c.cin == cin]
        reports = await registry.company_reports(company.id)
    assert company.name == "Gamma Mills Limited"
    assert [r.doc_id for r in reports] == [doc_id]
