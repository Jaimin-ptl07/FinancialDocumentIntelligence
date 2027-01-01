"""Session-scoped containers for integration tests.

WINDOWS: TC_HOST is read at IMPORT time (it is a dataclass field default), so it
MUST be set before `testcontainers` is imported — setting it later silently does
nothing. See testcontainers-python#1009 and #407.
"""

from __future__ import annotations

import os
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

if sys.platform == "win32":
    os.environ.setdefault("TC_HOST", "localhost")

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from minio import Minio
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from testcontainers.minio import MinioContainer
from testcontainers.postgres import PostgresContainer
from testcontainers.rabbitmq import RabbitMqContainer
from testcontainers.redis import RedisContainer

if TYPE_CHECKING:
    from fdi.infrastructure.storage.artifact_store import ArtifactStore

from fdi.core.config import get_settings
from tests.conftest import TEST_SIGNING_SECRET

BACKEND_DIR = Path(__file__).resolve().parents[2]

PG_IMAGE = "postgres:18.4"
# The same image the stack runs (docker/compose.yml): the final upstream MinIO
# release, mirrored into our GHCR and pinned by digest (ADR-0001). Upstream's
# Docker Hub repository is deleted, so `minio/minio:...` cannot be pulled on a
# fresh machine -- CI included. The package is private: CI logs in to ghcr.io
# with its GITHUB_TOKEN, and a developer machine needs `docker login ghcr.io`.
MINIO_IMAGE = (
    "ghcr.io/jaimin-ptl07/minio:RELEASE.2025-09-07T16-13-09Z"
    "@sha256:a1a8bd4ac40ad7881a245bab97323e18f971e4d4cba2c2007ec1bedd21cbaba2"
)
RABBITMQ_IMAGE = "rabbitmq:4.3.2-management"
REDIS_IMAGE = "redis:8.8.0"


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    """postgresql+asyncpg://test:test@host:port/test

    The method-level `driver` overrides the constructor default (psycopg2).
    Readiness runs `psql` INSIDE the container, so no Python driver is needed
    to wait — `driver="asyncpg"` cannot break the wait strategy.
    """
    with PostgresContainer(PG_IMAGE) as pg:
        yield pg.get_connection_url(driver="asyncpg")


@pytest.fixture(scope="session")
def minio_container() -> Iterator[MinioContainer]:
    with MinioContainer(MINIO_IMAGE) as mc:
        yield mc


@pytest.fixture(scope="session")
def minio_client(minio_container: MinioContainer) -> Minio:
    return minio_container.get_client()


@pytest.fixture(scope="session")
def minio_endpoint(minio_container: MinioContainer) -> str:
    """host:port, no scheme."""
    endpoint: str = minio_container.get_config()["endpoint"]
    return endpoint


@pytest.fixture(scope="session")
def amqp_url() -> Iterator[str]:
    """amqp://guest:guest@host:port/%2F

    RabbitMqContainer has NO url builder — assemble it. The default vhost '/'
    MUST be percent-encoded: the RabbitMQ URI spec says `vhost = segment`, so
    the common `...//` form is out of spec.
    """
    with RabbitMqContainer(RABBITMQ_IMAGE) as rabbit:
        p = rabbit.get_connection_params()
        user = quote(p.credentials.username, safe="")
        pwd = quote(p.credentials.password, safe="")
        vhost = quote(p.virtual_host, safe="")
        yield f"amqp://{user}:{pwd}@{p.host}:{p.port}/{vhost}"


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    """redis://host:port/0 — RedisContainer has no get_connection_url()."""
    with RedisContainer(REDIS_IMAGE) as rc:
        host = rc.get_container_host_ip()
        port = rc.get_exposed_port(rc.port)
        yield f"redis://{host}:{port}/0"


# Settings has six required fields and `alembic/env.py` builds one at import, so
# all six must exist even though a migration only ever uses database_url.
_SETTINGS_STUBS = {
    "FDI_BROKER_URL": "amqp://guest:guest@localhost:5672/%2F",
    "FDI_RESULT_BACKEND": "redis://localhost:6379/0",
    "FDI_S3_ENDPOINT": "localhost:9000",
    "FDI_S3_ACCESS_KEY": "minioadmin",
    "FDI_S3_SECRET_KEY": "minioadmin",
    "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
}

# Deliberately unroutable (port 1). Nothing should ever CONNECT to this: tests
# that touch Postgres inject `postgres_url` explicitly. If this URL ever appears
# in a connection error, a test read config it should have been given.
_STUB_DATABASE_URL = "postgresql+asyncpg://stub:stub@127.0.0.1:1/stub"


@pytest.fixture
def stub_fdi_env(_isolate_fdi_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The six required FDI_ vars, for tests that IMPORT a module reading Settings.

    `fdi.workers.app`'s module-level app reads `get_settings()` the first time
    its conf is read (#150) -- and binding a task (touching `run_stage_task.run`,
    `.app`, `.delay`) reads it. Importing `fdi.workers.tasks` alone no longer
    does. Measured with the prefix cleared:

        ValidationError: 6 validation errors for Settings
        database_url  Field required ...

    That collides with tests/conftest.py::_isolate_fdi_env, which clears the whole
    FDI_ prefix before EVERY test. `_alembic_applied` is not a source of these vars
    either -- it undoes them in its own `finally`, by design, so they are absent
    during every test body regardless of fixture order.

    Depending on `_isolate_fdi_env` EXPLICITLY is what makes this work: it pins the
    order in code rather than relying on pytest's autouse-before-non-autouse rule,
    so this fixture cannot be silently torn apart by a future reordering. The
    isolation fixture stays: it is what stops a developer's stray `FDI_FOO=1` from
    failing tests they never touched.

    These are STUBS. Every test here injects its real dependencies, so nothing
    connects to them; they exist only to get past `Settings()`. Teardown (env
    restore + `get_settings.cache_clear()`) is `_isolate_fdi_env`'s job.
    """
    monkeypatch.setenv("FDI_DATABASE_URL", _STUB_DATABASE_URL)
    for key, value in _SETTINGS_STUBS.items():
        monkeypatch.setenv(key, value)
    # _isolate_fdi_env cleared the cache before this fixture ran -- i.e. before
    # these vars existed. Clear again so the first get_settings() call sees them.
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def _alembic_applied(postgres_url: str) -> None:
    """Run migrations once per session against the container.

    Sync on purpose: `command.upgrade` calls `asyncio.run()` inside env.py, which
    would raise from within an already-running loop. pytest resolves sync
    fixtures outside the test's event loop, so this is the safe place for it.

    The env vars exist ONLY for the duration of the upgrade and are undone before
    this fixture returns -- deliberately not via `yield` + teardown. A
    session-scoped teardown runs after the LAST test, so a fixture that held them
    open would leave every unit test running with FDI_DATABASE_URL set and a
    `get_settings` cache pinned to a container that is about to die. Collection
    order makes that concrete: tests/integration runs before tests/unit, and
    tests/unit/test_config.py asserts that `Settings()` FAILS when required vars
    are absent. It survives today only because it monkeypatches every key it
    reads -- i.e. by luck, not design. Nothing after the upgrade needs the env:
    `migrated_engine` takes `postgres_url` directly.
    """
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setenv("FDI_DATABASE_URL", postgres_url)
        for key, value in _SETTINGS_STUBS.items():
            if key not in os.environ:
                monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        # No script_location override: `%(here)s/alembic` in the ini must resolve
        # on its own, or this fixture would hide a broken ini from the suite.
        command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.fixture
async def migrated_engine(
    postgres_url: str, _alembic_applied: None
) -> AsyncIterator[AsyncEngine]:
    """Function-scoped ON PURPOSE - do NOT make this session-scoped.

    pytest-asyncio 1.x runs each test on its own function-scoped event loop
    (asyncio_default_fixture_loop_scope defaults to None). A session-scoped
    async fixture would bind its pool to a different loop than the test using
    it, producing exactly the failure this project's spec warns about:
    `got Future attached to a different loop`.

    Function scope also mirrors production: every Celery task builds an engine
    inside its own asyncio.run() and disposes it in `finally`. The test should
    look like the thing it tests. The container stays session-scoped, so the
    cost is a connection handshake per test, not a container start.
    """
    engine = create_async_engine(postgres_url)
    yield engine
    await engine.dispose()


# The password every test Invitee gets. Not a secret -- it exists so fixtures
# read as fixtures and not as cryptography.
INVITEE_PASSWORD = "correct-horse-battery-staple"


@pytest.fixture
async def invitee(migrated_engine: AsyncEngine, _alembic_applied: None) -> tuple[str, str]:
    """(email, password) for one account, created the way the admin CLI
    creates accounts -- UserRepository + argon2, no signup shortcut exists.

    Unique per test on purpose: the container's Postgres is session-scoped,
    so a fixed email would collide with sibling tests' logins via the unique
    constraint."""
    from fdi.core.security import hash_password
    from fdi.infrastructure.db.engine import make_session_factory
    from fdi.modules.identity.repository import UserRepository

    email = f"invitee-{uuid.uuid4().hex}@example.test"
    factory = make_session_factory(migrated_engine)
    async with factory() as s:
        await UserRepository(s).create(
            email=email, password_hash=hash_password(INVITEE_PASSWORD)
        )
        await s.commit()
    return email, INVITEE_PASSWORD


async def authenticate(client: AsyncClient, creds: tuple[str, str]) -> None:
    """Log `client` in through the real /auth/login and arm its Authorization
    header, so every existing route test exercises the gate end to end
    instead of bypassing it.

    raise_for_status, not a soft skip: a broken login is a broken suite, and
    a test that quietly proceeded unauthenticated would be exactly the
    silence the gate exists to make loud."""
    email, password = creds
    r = await client.post("/auth/login", json={"email": email, "password": password})
    r.raise_for_status()
    token = r.json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"


def job_services(session_factory, store, **overrides):
    """`JobServices` for playing the worker eagerly (T5): every client off
    unless a test passes the fake its route was served. Importing the
    composition root also registers every job kind's handler (R3.2)."""
    from fdi.modules.evaluation.services.runner import CANDIDATES
    from fdi.workers.composition import JobServices

    fields = {
        "session_factory": session_factory,
        "store": store,
        "embedder": None,
        "vector_store": None,
        "agent_client": None,
        "extractor_client": None,
        "candidates": CANDIDATES,
    }
    fields.update(overrides)
    return JobServices(**fields)


# --- Company registry (S2.1): a Report through the real stage chain ---------
#
# Shared by test_company_registry, test_companies_api and test_company_backfill.
# `session_factory`/`store` here are the defaults; a module defining its own
# fixture of the same name overrides them, as most stage tests do.

COMPANY_CHAIN = (
    "ocr", "normalize", "ast", "structure", "graph", "provenance", "basis", "issuer",
)


@pytest.fixture
def session_factory(migrated_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    from fdi.infrastructure.db.engine import make_session_factory

    return make_session_factory(migrated_engine)


@pytest.fixture
async def store(minio_client: Minio) -> ArtifactStore:
    from fdi.infrastructure.storage.artifact_store import ArtifactStore

    s = ArtifactStore(minio_client, bucket="test-artifacts")
    await s.ensure_bucket()
    return s


def _paragraph(content: str, page: int, role: str | None = None) -> dict[str, object]:
    para: dict[str, object] = {
        "content": content,
        "boundingRegions": [{"pageNumber": page, "polygon": [0, 0, 1, 0, 1, 1, 0, 1]}],
    }
    if role is not None:
        para["role"] = role
    return para


async def ingest(
    session_factory,
    store,
    *,
    doc_key: str,
    lines: list[str],
    through: str = "issuer",
    headings: dict[int, str] | None = None,
) -> str:
    """Intake a Report whose page N carries `lines[N-1]` -- preceded by the
    section heading `headings[N]`, if any -- and run the stage chain up to and
    including `through`."""
    from fdi.modules.documents import intake_document

    doc = await intake_document(
        pdf=f"%PDF-1.7\n%fake-pdf-body-{uuid.uuid4()}\n".encode(),
        filename=f"{doc_key}.pdf",
        doc_key=doc_key,
        content_type="application/pdf",
        session_factory=session_factory,
        store=store,
    )
    await read_through(
        session_factory, store, doc.id, lines=lines, through=through, headings=headings
    )
    return doc.id


async def read_through(
    session_factory,
    store,
    doc_id: str,
    *,
    lines: list[str],
    through: str = "issuer",
    headings: dict[int, str] | None = None,
) -> None:
    """Run an already-uploaded Report's stage chain up to and including
    `through`, its page N carrying `lines[N-1]` (as `ingest`)."""
    from fdi.modules.companies.stages.issuer import IssuerStage
    from fdi.modules.documents import BasisStage, DagResolver
    from fdi.modules.documents.pipeline.registry import StageRegistry
    from fdi.modules.documents.ports.ocr import FakeOcrClient
    from fdi.modules.documents.stages.ast import AstStage
    from fdi.modules.documents.stages.graph import GraphStage
    from fdi.modules.documents.stages.normalize import NormalizeStage
    from fdi.modules.documents.stages.ocr import OcrStage
    from fdi.modules.documents.stages.provenance import ProvenanceStage
    from fdi.modules.documents.stages.structure import StructureStage
    from tests.support.run_stage import run_stage

    headings = headings or {}
    paragraphs = [_paragraph("Annual Report", 1, "title")]
    for n, line in enumerate(lines, start=1):
        if n in headings:
            paragraphs.append(_paragraph(headings[n], n, "sectionHeading"))
        paragraphs.append(_paragraph(line, n))
    ocr = FakeOcrClient({
        "content": " ".join(lines),
        "pages": [{"pageNumber": n, "lines": [], "words": []} for n in range(1, len(lines) + 1)],
        "paragraphs": paragraphs,
        "tables": [],
    })
    reg = StageRegistry()
    for stage in (
        OcrStage(), NormalizeStage(), AstStage(), StructureStage(),
        GraphStage(), ProvenanceStage(), BasisStage(), IssuerStage(),
    ):
        reg.register(stage)
    resolver = DagResolver(reg.all())
    for name in COMPANY_CHAIN[: COMPANY_CHAIN.index(through) + 1]:
        await run_stage(
            doc_id=doc_id, stage_name=name, run_id=str(uuid.uuid4()), correlation_id="c1",
            session_factory=session_factory, store=store, registry=reg, resolver=resolver,
            services={"ocr": ocr} if name == "ocr" else {},
        )


def fresh_cin() -> str:
    """A CIN no other test has used: the migrated database is shared across
    the session, so a fixed CIN would pile every test's Reports into one
    Company."""
    n = uuid.uuid4().int
    return f"L{n % 10**5:05d}MH2000PLC{(n // 10**5) % 10**6:06d}"


def acme_report(cin: str) -> list[str]:
    return [
        "Acme Widgets Limited had a record year.",
        f"Acme Widgets Limited CIN: {cin} Registered Office: Mumbai",
    ]


# --- Invitee-facing API clients and filed Reports (company registry tests) ---


@pytest.fixture
async def make_client(postgres_url, minio_endpoint, amqp_url, redis_url, monkeypatch):
    """`make_client(creds)` -> an app client logged in as `creds` (None: not
    logged in), so one test can read as two different Invitees. Test modules
    with their own `make_client` override this one."""
    from contextlib import asynccontextmanager

    from httpx import ASGITransport

    @asynccontextmanager
    async def _make(creds: tuple[str, str] | None):
        for key, value in {
            "FDI_DATABASE_URL": postgres_url,
            "FDI_BROKER_URL": amqp_url,
            "FDI_RESULT_BACKEND": redis_url,
            "FDI_S3_ENDPOINT": minio_endpoint,
            "FDI_S3_ACCESS_KEY": "minioadmin",
            "FDI_S3_SECRET_KEY": "minioadmin",
            "FDI_S3_BUCKET": "test-artifacts",
            "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
        }.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()

        from fdi.main import create_app

        app = create_app()
        async with app.router.lifespan_context(app):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                if creds is not None:
                    await authenticate(client, creds)
                yield client

    return _make


@pytest.fixture
async def another_invitee(session_factory) -> tuple[str, str]:
    """A second Invitee's (email, password), beside `invitee`."""
    from fdi.core.security import hash_password
    from fdi.modules.identity.repository import UserRepository

    email = f"invitee-{uuid.uuid4().hex}@example.test"
    async with session_factory() as s:
        await UserRepository(s).create(email=email, password_hash=hash_password(INVITEE_PASSWORD))
        await s.commit()
    return email, INVITEE_PASSWORD


async def file_report(session_factory, store) -> dict[str, str]:
    """Ingest an Acme Report under a fresh CIN and file it under its Company
    by the real path (`CompanyRegistry.resolve_report`)."""
    from fdi.modules.companies import CompanyRegistry

    cin = fresh_cin()
    doc_key = f"acme-{uuid.uuid4()}"
    doc_id = await ingest(session_factory, store, doc_key=doc_key, lines=acme_report(cin))
    async with session_factory() as s:
        link = await CompanyRegistry(s, store).resolve_report(doc_id)
        await s.commit()
    assert link.company_id is not None
    return {"cin": cin, "doc_key": doc_key, "doc_id": doc_id, "company_id": link.company_id}


@pytest.fixture
async def filed_report(session_factory, store) -> dict[str, str]:
    return await file_report(session_factory, store)


# --- Audit sentinel (UX7, #88, ADR-0018) -------------------------------------
#
# Every integration test that drives an `@audited` route through an app is
# also an Audit event test: a request answered 2xx must have written EXACTLY
# one `audit_event` row (with one of the route's declared actions) under its
# request id, and a request answered otherwise must have written none -- its
# transaction rolled back. So must a request that was sent again and got the stored
# answer of the first (#231). The sentinel watches requests at the correlation-id
# middleware every app installs, so no test has to opt in.

# Routes allowed to answer 2xx without a row: re-uploading bytes FDI already
# holds returns the existing Report and changes nothing, and a second press of Retry
# finds all of it asked for already.
_AUDIT_MAY_SKIP = frozenset({
    "report.uploaded", "report.processing_retried", "batch.report_retried"})

# Routes that change several Reports at once: one row for each, every one the declared action.
_AUDIT_WRITES_MANY = frozenset({"/api/v1/processing/stopped/retry"})

# Declared action -> further actions the same 2xx request may also write.
# Starting a registry eval first reaps any eval left queued or running past
# its deadline (its worker is gone): each reaped run is recorded as
# `llm_registry.eval_finished` in the same transaction, before the request's
# own `llm_registry.eval_started` (`fdi.modules.evaluation.services.llm_eval.start_eval`).
_AUDIT_MAY_ALSO_WRITE: dict[str, frozenset[str]] = {
    "llm_registry.eval_started": frozenset({"llm_registry.eval_finished"}),
}


@pytest.fixture(autouse=True)
def _audit_sentinel(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    import asyncio

    from sqlalchemy import text

    from fdi.api import middleware
    from fdi.modules.audit.dependencies import AUDITED

    seen: list[tuple[object, str, str, int | None, str | None, bool]] = []
    original = middleware.CorrelationIdMiddleware.__call__

    async def watched(self, scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] != "http":
            await original(self, scope, receive, send)
            return
        answer: dict[str, object] = {}

        async def capture(message):  # type: ignore[no-untyped-def]
            if message["type"] == "http.response.start":
                answer["status"] = message["status"]
                for name, value in message.get("headers", []):
                    if name.decode().lower() == middleware.HEADER:
                        answer["request_id"] = value.decode()
                    if name.decode().lower() == "idempotency-replayed":
                        answer["replayed"] = True
            await send(message)

        try:
            await original(self, scope, receive, capture)
        finally:
            seen.append((scope.get("endpoint"), scope["method"], scope["path"],
                         answer.get("status"), answer.get("request_id"),  # type: ignore[arg-type]
                         "replayed" in answer))

    monkeypatch.setattr(middleware.CorrelationIdMiddleware, "__call__", watched)
    yield
    checks = [s for s in seen if s[0] in AUDITED and s[4]]
    if not checks:
        return
    url = request.getfixturevalue("postgres_url")

    async def actions_by_request() -> dict[str, list[str]]:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                rows = (await conn.execute(
                    text("SELECT request_id, action FROM audit_event "
                         "WHERE request_id = ANY(:ids)"),
                    {"ids": [s[4] for s in checks]},
                )).all()
        finally:
            await engine.dispose()
        found: dict[str, list[str]] = {}
        for rid, action in rows:
            found.setdefault(rid, []).append(action)
        return found

    found = asyncio.run(actions_by_request())
    problems = []
    for endpoint, method, path, status, rid, replayed in checks:
        declared = AUDITED[endpoint]  # type: ignore[index]
        actions = found.get(rid or "", [])
        ok_status = status is not None and 200 <= status < 300
        if replayed:
            if actions:
                problems.append(f"{method} {path} -> {status}: a stored answer, yet wrote "
                                f"{actions}")
        elif ok_status:
            extra = frozenset().union(*(_AUDIT_MAY_ALSO_WRITE.get(a, frozenset())
                                        for a in declared))
            own = [a for a in actions if a in declared]
            many = path in _AUDIT_WRITES_MANY and len(own) > 1
            if (len(own) == 1 or many) and all(a in declared or a in extra for a in actions):
                continue
            if not actions and declared & _AUDIT_MAY_SKIP:
                continue
            problems.append(f"{method} {path} -> {status}: expected one of {sorted(declared)} "
                            f"once, found {actions}")
        elif actions:
            problems.append(f"{method} {path} -> {status}: refused, yet wrote {actions}")
    assert not problems, "Audit events do not match the requests:\n" + "\n".join(problems)
