"""Throwaway containers that process Reports as production does.

Workers, APIs and relays run the image of `backend/Dockerfile` with this working
tree's `src`, `tests` and `alembic` mounted over it, so what runs is the code
under test. Containers, not processes: prefork and hard time limits do not exist
on Windows, and a scenario must be able to kill one outright.

The image (`fdi-harness:<hash of what it is built from>`) stays for the next run.
Everything else a cluster creates carries the label `LABEL=<cluster id>` and is
removed on exit, also when starting fails; if the test process itself is killed,
testcontainers' reaper removes it.
"""

import asyncio
import hashlib
import io
import logging
import os
import subprocess
import tarfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from types import TracebackType
from typing import Self

# First: on Windows it sets TC_HOST, which testcontainers reads when imported.
from tests.integration.conftest import (  # isort: split
    INVITEE_PASSWORD,
    MINIO_IMAGE,
    PG_IMAGE,
    RABBITMQ_IMAGE,
    REDIS_IMAGE,
    authenticate,
)

import asyncpg
import docker
import docker.errors
import httpx
from testcontainers.core.config import testcontainers_config
from testcontainers.core.container import DockerContainer, Reaper
from testcontainers.core.network import Network

from tests.conftest import TEST_SIGNING_SECRET
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.waiting import (
    ReplicaCrashed,
    Replicas,
    Snapshot,
    find_connection,
    raise_or_note,
    run_all,
    wait_for,
)

LABEL = "fdi.harness.cluster"

logger = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[4]
_BACKEND = _REPO / "backend"

# Where the working tree is mounted. `src` comes first on PYTHONPATH, so it wins
# over the copy of `fdi` installed in the image.
_WORK = "/work/backend"
_MOUNTS = (
    (_BACKEND / "src", f"{_WORK}/src"),
    (_BACKEND / "tests", f"{_WORK}/tests"),
    (_BACKEND / "alembic", "/app/alembic"),
)

# What the image is built from. `src` is left out of the hash, not the build:
# the mounted one is what runs, so a code change needs no new image.
_IMAGE_INPUTS = (
    "backend/Dockerfile", "backend/pyproject.toml", "backend/uv.lock", "backend/alembic.ini",
    "docs/architecture/field-extraction-schema.json",
    "docs/architecture/field-extraction-schema.v4_3.json",
    "docs/groundtruth",
)
_UNHASHED_IMAGE_INPUTS = ("backend/src", "backend/alembic")

# Generous: on a slow disk RabbitMQ alone can take over two minutes the first time.
_READY_SECONDS = 300.0
# A build from scratch took 24 minutes on a slow disk; CI ends the job after 60.
_BUILD_SECONDS = 45 * 60
# For a connection from the host to a container that is up.
_CONNECT_SECONDS = 120.0
_STOP_SECONDS = 20
_POLL_SECONDS = 0.2
_LOG_LINES = 40


@dataclass(frozen=True)
class _Service:
    """A backing service, reachable in the network under its name."""

    image: str
    # A command that exits 0 inside the container once it serves, or what it logs then.
    ready: tuple[str, ...] | bytes
    env: Mapping[str, str]
    memory: str
    command: tuple[str, ...] = ()
    host_port: int | None = None
    mount: tuple[Path, str] | None = None


_SERVICES: Mapping[str, _Service] = {
    # Over TCP: while it initialises, Postgres listens on its socket only.
    "postgres": _Service(
        PG_IMAGE, ("pg_isready", "-h", "127.0.0.1", "-U", "fdi", "-d", "fdi"),
        {"POSTGRES_USER": "fdi", "POSTGRES_PASSWORD": "fdi", "POSTGRES_DB": "fdi",
         "POSTGRES_INITDB_ARGS": "--no-sync"}, "512m",
        # A scenario kills containers, not the machine, so nothing unsynced is lost.
        command=("postgres", "-c", "fsync=off"), host_port=5432),
    # The product's own broker configuration: without it Celery cannot start.
    "rabbitmq": _Service(
        # Its own check command starts an Erlang VM each time it is asked.
        RABBITMQ_IMAGE, b"Server startup complete",
        {"RABBITMQ_DEFAULT_USER": "fdi", "RABBITMQ_DEFAULT_PASS": "fdi"}, "768m",
        mount=(_REPO / "docker" / "rabbitmq.conf", "/etc/rabbitmq/conf.d/20-fdi.conf")),
    "redis": _Service(REDIS_IMAGE, ("sh", "-c", "redis-cli ping | grep -q PONG"), {}, "128m"),
    "minio": _Service(
        MINIO_IMAGE, ("mc", "ready", "local"),
        {"MINIO_ROOT_USER": "minioadmin", "MINIO_ROOT_PASSWORD": "minioadmin"}, "512m",
        command=("server", "/data")),
}

# As in docker/compose.yml, but for the worker's app.
_COMMANDS: Mapping[str, tuple[str, ...]] = {
    "worker": ("celery", "-A", "tests.harness.processing.worker_app", "worker",
               "-Q", "celery", "--pool=prefork", "--loglevel=INFO"),
    "api": (),  # the image's own command
    "relay": ("fdi-agent", "relay"),
}
# What each prints once it is working; the API is asked over HTTP instead.
_READY_LOG: Mapping[str, bytes] = {"worker": b" ready.", "relay": b"outbox.relay_started"}
_API_PORT = 8000
# Well above what each needs: a runaway test hits its own limit, not the machine's.
_MEMORY: Mapping[str, str] = {"worker": "1536m", "api": "1g", "relay": "768m", "migrate": "1g"}


class Cluster:
    """`async with Cluster(azure) as c`: a running system with nothing in it.

    `env` adds or changes FDI_ settings of every product container, except those
    that decide which outside services it talks to."""

    def __init__(self, azure: FakeAzure, *, workers: int = 1, apis: int = 1, relays: int = 1,
                 env: Mapping[str, str] | None = None) -> None:
        self.id = uuid.uuid4().hex[:12]
        self._counts = {"worker": workers, "api": apis, "relay": relays}
        self._env = _product_env(azure, env or {})
        self._docker = docker.from_env()
        self._network = Network(docker_network_kw={"labels": {LABEL: self.id}})
        self._image = ""
        self._services: dict[str, DockerContainer] = {}
        self._replicas: dict[str, list[DockerContainer]] = {role: [] for role in _COMMANDS}
        self._tracked = Replicas()
        self._company_id = ""
        self._email = f"invitee-{self.id}@example.test"

    async def __aenter__(self) -> Self:
        starting = asyncio.ensure_future(asyncio.to_thread(self._start))
        try:
            await asyncio.shield(starting)
            await self._create_company()
        except BaseException as exc:
            # A cancelled test leaves the thread creating containers: let it finish.
            await asyncio.wait([starting])
            try:
                exc.add_note(await asyncio.to_thread(self._logs))
            except Exception as unread:
                exc.add_note(f"the logs cannot be read: {unread!r}")
            raise_or_note("cleaning up failed", await asyncio.to_thread(self._remove_everything),
                          exc)
            raise
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None,
                        exc: BaseException | None, tb: TracebackType | None) -> None:
        """Fails a test that passed if a replica crashed or something is left behind."""
        errors: list[Exception] = []
        if exc is None:
            try:
                await asyncio.to_thread(self._check_replicas)
            except Exception as crash:
                errors.append(crash)
        errors += await asyncio.to_thread(self._remove_everything)
        raise_or_note("the cluster did not end well", errors, exc)

    # --- what a scenario does ------------------------------------------------

    async def upload(self, pdf: bytes, *, year: str) -> str:
        """Upload `pdf` as an Invitee does; returns the Report's id. Reports with
        the same bytes, or for the same year, are one Report to the product."""
        async with self._api() as api:
            response = await api.post(
                f"/api/v1/companies/{self._company_id}/reports", data={"fiscal_year": year},
                files={"file": ("report.pdf", pdf, "application/pdf")})
            _check(response)
            return str(response.json()["report"]["doc_id"])

    async def kill(self, role: str, index: int = 0) -> None:
        """SIGKILL one container of `role`: nothing in it gets to clean up."""
        await asyncio.to_thread(self._kill, role, self._replicas[role][index])

    async def start(self, role: str) -> None:
        """Start the first killed container of `role` again; with none killed,
        add one. Returns when it is working."""
        await asyncio.to_thread(self._start_replica, role)

    async def restore(self, role: str) -> None:
        """Start every killed container of `role` again."""
        while self._tracked.to_restart(role) is not None:
            await self.start(role)

    async def stop_service(self, name: str) -> None:
        """Stop postgres, rabbitmq, redis or minio, as an operator would. Its data stays."""
        container = self._services[name].get_wrapped_container()
        await asyncio.to_thread(container.stop, timeout=_STOP_SECONDS)

    async def start_service(self, name: str) -> None:
        """Start a stopped service with the data it had. Returns when it serves."""
        await asyncio.to_thread(self._restart_service, name)

    async def purge_queue(self) -> None:
        """Lose every message waiting for a pipeline worker. One a worker already
        holds stays with it."""
        await asyncio.to_thread(
            _exec, self._services["rabbitmq"], ("rabbitmqctl", "purge_queue", "celery"))

    async def run_in(self, role: str, *command: str, index: int = 0) -> str:
        """Run `command` in a container of `role`; returns what it prints."""
        return await asyncio.to_thread(_exec, self._replicas[role][index], command)

    async def steps(self, doc_id: str) -> list[dict[str, object]]:
        """The Report's `stage_run` rows, oldest first."""
        deadline = time.monotonic() + _CONNECT_SECONDS
        while True:
            try:
                return [s for s in await self._all_steps() if s["doc_id"] == doc_id]
            except TimeoutError:  # a connection lost on the way: see find_connection
                if time.monotonic() > deadline:
                    raise
                logger.warning("reading the steps timed out; reading them again")

    async def until(self, predicate: Callable[[Snapshot], bool], timeout_s: float) -> float:
        """Wait until `predicate` holds; returns the seconds it took. Postgres may
        be down meanwhile. On timeout, says what the steps and containers did.
        Fails at once if a replica exited that no scenario killed."""
        async def read() -> Snapshot:
            await asyncio.to_thread(self._check_replicas)
            return Snapshot(await self._all_steps())

        return await wait_for(
            read, predicate, timeout_s, logs=self._logs,
            transient=(OSError, asyncpg.PostgresError, asyncpg.InterfaceError,
                       docker.errors.APIError))

    # --- the API and the database, from the host -----------------------------

    def _api(self) -> "_LoggedIn":
        alive = next((c for c in self._replicas["api"] if _is_running(c)), None)
        if alive is None:
            raise RuntimeError("no API container is running")
        return _LoggedIn(alive, self._email)

    async def _create_company(self) -> None:
        async with self._api() as api:
            response = await api.post("/api/v1/companies", json={
                "name": "Meridian Harness Components Limited", "cin": "L29100MH1998PLC123456"})
            _check(response)
            self._company_id = response.json()["id"]

    async def _all_steps(self) -> list[dict[str, object]]:
        postgres = self._services["postgres"]
        # Looked up each time: Docker gives a restarted container another host port.
        port = await asyncio.to_thread(_host_port, postgres, 5432)
        connection = await asyncpg.connect(
            host=postgres.get_container_host_ip(), port=port, user="fdi", password="fdi",
            database="fdi", timeout=5)
        try:
            rows = await connection.fetch(
                "SELECT * FROM stage_run ORDER BY created_at, id", timeout=5)
        finally:
            await connection.close(timeout=5)
        return [dict(row) for row in rows]

    # --- containers; all of it blocks, and runs in a thread -------------------

    def _start(self) -> None:
        # Before anything else runs: a build is heavy, and usually not needed.
        self._image = _ensure_image()
        if not testcontainers_config.ryuk_disabled:
            # Now, once: containers started in parallel would each start a reaper.
            Reaper.get_instance()
        self._network.create()
        with ThreadPoolExecutor() as pool:
            services = {name: pool.submit(self._start_service, name) for name in _SERVICES}
            # It needs Postgres only, and RabbitMQ is slow to start.
            services["postgres"].result()
            self._migrate()
            for service in services.values():
                service.result()
            for replica in [pool.submit(self._add_replica, role)
                            for role, count in self._counts.items() for _ in range(count)]:
                replica.result()

    def _container(self, image: str, name: str, memory: str, **more: object) -> DockerContainer:
        return (DockerContainer(image).with_name(f"harness-{self.id}-{name}")
                .with_network(self._network).with_network_aliases(name)
                # The same limit with swap: none of it may be swap.
                .with_kwargs(labels={LABEL: self.id}, mem_limit=memory, memswap_limit=memory,
                             **more))

    def _start_service(self, name: str) -> None:
        service = _SERVICES[name]
        # A fixed hostname: RabbitMQ keeps its queues under it (#173).
        container = self._container(
            service.image, name, service.memory, hostname=name).with_envs(**service.env)
        if service.command:
            container.with_command(list(service.command))
        if service.host_port is not None:
            container.with_exposed_ports(service.host_port)
        if service.mount is not None:
            container.with_volume_mapping(*map(str, service.mount), "ro")
        self._services[name] = container.start()
        self._wait_for_service(name)

    def _restart_service(self, name: str) -> None:
        self._services[name].get_wrapped_container().start()
        self._wait_for_service(name)

    def _wait_for_service(self, name: str) -> None:
        container = self._services[name].get_wrapped_container()
        ready = _SERVICES[name].ready
        if isinstance(ready, bytes):
            _wait(name, container, _logged(container, ready))
        else:
            _wait(name, container, lambda: container.exec_run(list(ready)).exit_code == 0)

    def _product_container(self, role: str, name: str,
                           command: Sequence[str]) -> DockerContainer:
        container = self._container(
            self._image, name, _MEMORY[role],
            # Docker Desktop knows this name by itself; Linux needs telling.
            extra_hosts={"host.docker.internal": "host-gateway"}).with_envs(**self._env)
        for source, target in _MOUNTS:
            container.with_volume_mapping(str(source), target, "ro")
        if command:
            container.with_command(list(command))
        return container

    def _migrate(self) -> None:
        container = self._product_container("migrate", "migrate", (
            "python", "-m", "tests.harness.processing.migrate", self._email, INVITEE_PASSWORD,
        )).start()
        wrapped = container.get_wrapped_container()
        if wrapped.wait(timeout=_READY_SECONDS)["StatusCode"] != 0:
            raise RuntimeError(f"the migration failed\n{_log_tail(wrapped)}")

    def _add_replica(self, role: str) -> None:
        replicas = self._replicas[role]
        container = self._product_container(
            role, f"{role}-{uuid.uuid4().hex[:6]}", _COMMANDS[role])
        if role == "api":
            container.with_exposed_ports(_API_PORT)
        container.start()
        replicas.append(container)
        self._wait_for_replica(role, container)

    def _start_replica(self, role: str) -> None:
        id = self._tracked.to_restart(role)
        if id is None:
            self._add_replica(role)
            return
        killed = next(c for c in self._replicas[role] if c.get_wrapped_container().id == id)
        killed.get_wrapped_container().start()
        self._tracked.started(role, id)
        self._wait_for_replica(role, killed)

    def _wait_for_replica(self, role: str, replica: DockerContainer) -> None:
        container = replica.get_wrapped_container()
        if role == "api":
            _wait(role, container,
                  lambda: _answers(f"{_host_url(replica, _API_PORT)}/health"))
        else:
            _wait(role, container, _logged(container, _READY_LOG[role]))

    def _kill(self, role: str, replica: DockerContainer) -> None:
        container = replica.get_wrapped_container()
        # Before it dies, or a check at that moment would call it a crash.
        self._tracked.killed(role, container.id)
        try:
            container.kill(signal="SIGKILL")
        except docker.errors.APIError:
            self._tracked.started(role, container.id)  # it had exited already
            raise
        container.wait(timeout=_STOP_SECONDS)

    def _check_replicas(self) -> None:
        names = {replica.get_wrapped_container().id: f"{role} {index}"
                 for role, replicas in self._replicas.items()
                 for index, replica in enumerate(replicas)}
        exited = {c.id for c in self._docker.containers.list(
            all=True, sparse=True,
            filters={"label": f"{LABEL}={self.id}", "status": ["exited", "dead"]})}
        if crashed := self._tracked.crashed(names, exited):
            raise ReplicaCrashed(
                f"exited without being killed: {', '.join(crashed)}\n{self._logs()}")

    def _logs(self) -> str:
        return "\n".join(
            f"--- {role} {index}\n{_log_tail(replica.get_wrapped_container())}"
            for role, replicas in self._replicas.items()
            for index, replica in enumerate(replicas))

    def _remove_everything(self) -> list[Exception]:
        """By label, not from our own lists: a container whose start failed is in
        none. Tries everything; returns what could not be removed."""
        mine = {"label": f"{LABEL}={self.id}"}

        def containers() -> list[Callable[[], object]]:
            return [partial(c.remove, force=True, v=True)
                    for c in self._docker.containers.list(all=True, filters=mine)]

        def networks() -> list[Callable[[], object]]:
            return [n.remove for n in self._docker.networks.list(filters=mine)]

        errors: list[Exception] = []
        for find in (containers, networks):
            try:
                errors += run_all(find(), ignore=docker.errors.NotFound)
            except Exception as exc:
                errors.append(exc)
        self._docker.close()
        return errors


class _LoggedIn:
    """An HTTP client of one API, logged in as the cluster's Invitee. The login and
    what follows go over a connection known to work, each sent once: see
    `find_connection`."""

    def __init__(self, replica: DockerContainer, email: str) -> None:
        self._client = httpx.AsyncClient(base_url=_host_url(replica, _API_PORT), timeout=60)
        self._replica = replica
        self._email = email

    async def __aenter__(self) -> httpx.AsyncClient:
        try:
            await find_connection(self._client, partial(_check_from_inside, self._replica),
                                  _CONNECT_SECONDS)
            await authenticate(self._client, (self._email, INVITEE_PASSWORD))
        except BaseException:
            await self._client.aclose()
            raise
        return self._client

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()


def _product_env(azure: FakeAzure, extra: Mapping[str, str]) -> dict[str, str]:
    """The whole environment of a product container. No .env file is read, and
    every outside service is either the fake or off."""
    outside = {
        "FDI_AZURE_DI_ENDPOINT": azure.url, "FDI_AZURE_DI_KEY": "fake",
        "FDI_GPT_ENDPOINT": azure.url, "FDI_GPT_KEY": "fake",
        "HARNESS_VECTORS_URL": f"{azure.url}/vectors",
        # Empty is off (fdi.core.config).
        "FDI_LANGFUSE_HOST": "", "FDI_LANGFUSE_PUBLIC_KEY": "", "FDI_LANGFUSE_SECRET_KEY": "",
        "FDI_SENTRY_DSN": "", "FDI_ATLAS_ENDPOINT": "", "FDI_ATLAS_API_KEY": "",
        "FDI_MILVUS_URI": "",
        # Importing pymilvus loads the nearest .env.
        "PYTHON_DOTENV_DISABLED": "1",
    }
    if fixed := sorted(outside.keys() & extra.keys()):
        raise ValueError(f"a scenario cannot change {fixed}: no test may reach a real service")
    return {
        "PYTHONPATH": f"{_WORK}/src:{_WORK}",
        "FDI_DATABASE_URL": "postgresql+asyncpg://fdi:fdi@postgres:5432/fdi",
        "FDI_BROKER_URL": "amqp://fdi:fdi@rabbitmq:5672/%2F",
        "FDI_RESULT_BACKEND": "redis://redis:6379/0",
        "FDI_S3_ENDPOINT": "minio:9000",
        "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
        "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
        # The default schema names no concepts, so nothing would be mapped and
        # the mapping step would never call the model.
        "FDI_EXTRACTION_SCHEMA_PATH": "/app/docs/architecture/field-extraction-schema.v4_3.json",
        "FDI_AGENT_LEASE_SECONDS": "10",
        **extra, **outside,
    }


def _ensure_image() -> str:
    """The tag of the image for the current inputs, built if this machine lacks it."""
    digest = hashlib.sha256()
    for name, path in _files(_IMAGE_INPUTS):
        digest.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    tag = f"fdi-harness:{digest.hexdigest()[:12]}"
    client = docker.from_env()
    try:
        client.images.get(tag)
        return tag
    except docker.errors.ImageNotFound:
        pass
    finally:
        client.close()
    # Sent as an archive of exactly these files, so no .env or .venv lying in the
    # working tree can get in. The CLI, because docker-py cannot use BuildKit.
    context = io.BytesIO()
    # GNU format: buildx does not see that the default one is an archive.
    with tarfile.open(fileobj=context, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for name, path in _files(_IMAGE_INPUTS + _UNHASHED_IMAGE_INPUTS):
            archive.add(path, arcname=name)
    built = subprocess.run(
        ["docker", "build", "-f", "backend/Dockerfile", "-t", tag, "-"],
        input=context.getvalue(), capture_output=True, timeout=_BUILD_SECONDS,
        env={**os.environ, "DOCKER_BUILDKIT": "1"})
    if built.returncode != 0:
        raise RuntimeError(f"the image did not build\n{built.stderr.decode(errors='replace')}")
    return tag


def _files(names: Sequence[str]) -> list[tuple[str, Path]]:
    """(path in the repo, file) of each name; a directory is all files under it."""
    found = [p for name in names
             for p in ((_REPO / name).rglob("*") if (_REPO / name).is_dir() else [_REPO / name])]
    return sorted((p.relative_to(_REPO).as_posix(), p) for p in found
                  if p.is_file() and "__pycache__" not in p.parts)


def _wait(name: str, container: docker.models.containers.Container,
          ready: Callable[[], bool]) -> None:
    deadline = time.monotonic() + _READY_SECONDS
    while True:
        try:
            if ready():
                return
        except (docker.errors.APIError, OSError):
            pass  # not running yet, or no longer (the check below tells), or Docker is slow
        container.reload()
        if container.status == "exited":
            raise RuntimeError(f"{name} exited while starting\n{_log_tail(container)}")
        if time.monotonic() > deadline:
            raise RuntimeError(
                f"{name} is not ready after {_READY_SECONDS:.0f} s\n{_log_tail(container)}")
        time.sleep(_POLL_SECONDS)


def _logged(container: docker.models.containers.Container, text: bytes) -> Callable[[], bool]:
    """Whether it has logged `text` since it last started: a restart keeps the log."""
    container.reload()
    since = datetime.fromisoformat(container.attrs["State"]["StartedAt"]).timestamp()
    return lambda: text in container.logs(since=since)


def _is_running(container: DockerContainer) -> bool:
    container.reload()
    return container.status == "running"


def _exec(container: DockerContainer, command: Sequence[str]) -> str:
    result = container.exec(list(command))
    output = result.output.decode(errors="replace")
    if result.exit_code != 0:
        raise RuntimeError(f"{' '.join(command)[:80]} exited {result.exit_code}\n{output}")
    return output


def _log_tail(container: docker.models.containers.Container) -> str:
    return container.logs(tail=_LOG_LINES).decode(errors="replace")


def _host_port(container: DockerContainer, port: int) -> int:
    wrapped = container.get_wrapped_container()
    wrapped.reload()
    published = wrapped.ports.get(f"{port}/tcp")
    if not published:
        raise ConnectionError(f"{wrapped.name} is not running")
    return int(published[0]["HostPort"])


def _host_url(container: DockerContainer, port: int) -> str:
    return f"http://{container.get_container_host_ip()}:{_host_port(container, port)}"


def _check_from_inside(api: DockerContainer) -> None:
    ask = (f"import urllib.request; "
           f"urllib.request.urlopen('http://127.0.0.1:{_API_PORT}/health', timeout=5)")
    try:
        _exec(api, ("python", "-c", ask))
    except (RuntimeError, docker.errors.APIError) as exc:
        raise RuntimeError(f"the API does not answer\n{exc}") from exc


def _answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return bool(response.status == 200)
    except (OSError, urllib.error.URLError):
        return False


def _check(response: httpx.Response) -> None:
    if response.is_error:
        raise RuntimeError(f"{response.request.url} answered {response.status_code}: "
                           f"{response.text[:500]}")
