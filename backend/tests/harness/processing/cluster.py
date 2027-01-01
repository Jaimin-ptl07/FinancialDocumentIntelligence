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
import urllib.error
import urllib.request
import uuid
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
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

from tests.harness.processing.containers import (
    READY_SECONDS,
    execute,
    host_port,
    log_tail,
    logged,
    signal_owners,
    wait_until_ready,
)
from tests.harness.processing.environment import WORK, product_env
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.report import REPORT_CIN
from tests.harness.processing.stores import CONNECT_SECONDS, LANE_QUEUES, Stores
from tests.harness.processing.waiting import (
    Queue,
    ReplicaCrashed,
    Replicas,
    Snapshot,
    find_connection,
    hold_still,
    raise_or_note,
    run_all,
    wait_for,
)

LABEL = "fdi.harness.cluster"

logger = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[4]
_BACKEND = _REPO / "backend"

_MOUNTS = (
    (_BACKEND / "src", f"{WORK}/src"),
    (_BACKEND / "tests", f"{WORK}/tests"),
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

# A build from scratch took 24 minutes on a slow disk; CI ends the job after 60.
_BUILD_SECONDS = 45 * 60
_STOP_SECONDS = 20
# For the steps a scenario left behind to end.
_TIDY_SECONDS = 60


@dataclass(frozen=True)
class _Service:
    """A backing service, reachable in the network under its name."""

    image: str
    # A command that exits 0 inside the container once it serves, or what it logs then.
    ready: tuple[str, ...] | bytes
    env: Mapping[str, str]
    memory: str
    command: tuple[str, ...] = ()
    host_ports: tuple[int, ...] = ()
    mount: tuple[Path, str] | None = None


_SERVICES: Mapping[str, _Service] = {
    # Over TCP: while it initialises, Postgres listens on its socket only.
    "postgres": _Service(
        PG_IMAGE, ("pg_isready", "-h", "127.0.0.1", "-U", "fdi", "-d", "fdi"),
        {"POSTGRES_USER": "fdi", "POSTGRES_PASSWORD": "fdi", "POSTGRES_DB": "fdi",
         "POSTGRES_INITDB_ARGS": "--no-sync"}, "512m",
        # A scenario kills containers, not the machine, so nothing unsynced is lost.
        command=("postgres", "-c", "fsync=off"), host_ports=(5432,)),
    # The product's own broker configuration: without it Celery cannot start.
    "rabbitmq": _Service(
        # Its own check command starts an Erlang VM each time it is asked.
        RABBITMQ_IMAGE, b"Server startup complete",
        {"RABBITMQ_DEFAULT_USER": "fdi", "RABBITMQ_DEFAULT_PASS": "fdi"}, "768m",
        host_ports=(15672,),
        mount=(_REPO / "docker" / "rabbitmq.conf", "/etc/rabbitmq/conf.d/20-fdi.conf")),
    "redis": _Service(REDIS_IMAGE, ("sh", "-c", "redis-cli ping | grep -q PONG"), {}, "128m"),
    "minio": _Service(
        MINIO_IMAGE, ("mc", "ready", "local"),
        {"MINIO_ROOT_USER": "minioadmin", "MINIO_ROOT_PASSWORD": "minioadmin"}, "512m",
        command=("server", "/data"), host_ports=(9000,)),
}

# As in docker/compose.yml and the image, but for the worker's and the API's app.
_COMMANDS: Mapping[str, tuple[str, ...]] = {
    "worker": ("celery", "-A", "tests.harness.processing.worker_app", "worker",
               "-Q", "celery", "--pool=prefork", "--loglevel=INFO"),
    "azure-worker": ("celery", "-A", "tests.harness.processing.worker_app", "worker",
                     "-Q", "fdi.azure", "-n", "azure@%h", "--pool=prefork", "--loglevel=INFO"),
    "api": ("uvicorn", "tests.harness.processing.api_app:app", "--host", "0.0.0.0",
            "--port", "8000"),
    "relay": ("fdi-agent", "relay"),
}
# What each prints once it is working; the API is asked over HTTP instead.
_READY_LOG: Mapping[str, bytes] = {"worker": b" ready.", "azure-worker": b" ready.",
                                "relay": b"outbox.relay_started"}
_API_PORT = 8000
# Well above what each needs: a runaway test hits its own limit, not the machine's.
_MEMORY: Mapping[str, str] = {"worker": "1536m", "azure-worker": "1536m", "api": "1g",
                             "relay": "768m", "migrate": "1g"}


class Refused(RuntimeError):
    """The API answered with an error."""

    def __init__(self, response: httpx.Response) -> None:
        self.status = response.status_code
        super().__init__(f"{response.request.method} {response.request.url} answered "
                         f"{response.status_code}: {response.text[:500]}")


class Cluster:
    """`async with Cluster(azure) as c`: a running system with nothing in it.

    `env` adds or changes FDI_ settings of every product container, except those
    that decide which outside services it talks to. With `FDI_SPLIT_LANES` there is one
    worker more, for the steps that wait for Azure."""

    def __init__(self, azure: FakeAzure, *, workers: int = 1, apis: int = 1, relays: int = 1,
                 env: Mapping[str, str] | None = None) -> None:
        self.id = uuid.uuid4().hex[:12]
        self._lanes = (env or {}).get("FDI_SPLIT_LANES", "").lower() == "true"
        self._counts = {"worker": workers, "azure-worker": int(self._lanes), "api": apis,
                        "relay": relays}
        self._env = product_env(azure.url, env or {})
        self._docker = docker.from_env()
        self._network = Network(docker_network_kw={"labels": {LABEL: self.id}})
        self._image = ""
        self._services: dict[str, DockerContainer] = {}
        self.stores = Stores(self._address_of)
        self._replicas: dict[str, list[DockerContainer]] = {role: [] for role in _COMMANDS}
        self._tracked = Replicas()
        self._paused: set[tuple[str, int]] = set()
        self._stopped: set[str] = set()
        self.company_id = ""  # the Company the report names
        self.email = f"invitee-{self.id}@example.test"

    async def __aenter__(self) -> Self:
        starting = asyncio.ensure_future(asyncio.to_thread(self._start))
        try:
            await asyncio.shield(starting)
            self.company_id = await self.create_company(
                "Meridian Harness Components Limited", REPORT_CIN)
        except BaseException as exc:
            # A cancelled test leaves the thread creating containers: let it finish.
            await asyncio.wait([starting])
            exc.add_note(await asyncio.to_thread(self._logs))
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
        the same bytes, or for the same year, are one Report to the product.
        Raises `Refused` if the API does not take it."""
        async with self._api() as api:
            return await self._upload(api, pdf, year)

    async def upload_together(self, reports: Sequence[tuple[bytes, str]]) -> list[str]:
        """Upload every (pdf, year) at the same time; returns their ids in order."""
        async with self._api() as api:
            return list(await asyncio.gather(
                *(self._upload(api, pdf, year) for pdf, year in reports)))

    async def become_admin(self) -> None:
        await self.run_in("api", "fdi-admin", "grant-admin", "--email", self.email)

    async def start_batch(self, reports: Sequence[tuple[bytes, str]], *,
                          limit_inr: float = 10000) -> tuple[str, list[str]]:
        """Upload every (pdf, year) into a Batch and start it, as an admin does; returns its
        id and theirs in order."""
        await self.become_admin()
        created = await self.request(
            "POST", "/api/v1/batches", {"name": "A Batch", "spending_limit_inr": limit_inr})
        batch_id = str(created.json()["id"])
        async with self._api() as api:
            docs = list(await asyncio.gather(
                *(self._upload(api, pdf, year, batch_id=batch_id) for pdf, year in reports)))
        await self.request("POST", f"/api/v1/batches/{batch_id}/start")
        return batch_id, docs

    async def _upload(self, api: httpx.AsyncClient, pdf: bytes, year: str, **form: str) -> str:
        response = await api.post(
            f"/api/v1/companies/{self.company_id}/reports", data={"fiscal_year": year, **form},
            files={"file": ("report.pdf", pdf, "application/pdf")})
        _check(response)
        return str(response.json()["report"]["doc_id"])

    async def request(self, method: str, path: str, body: object = None) -> httpx.Response:
        """Any other request of the same Invitee. Raises `Refused` for an error."""
        async with self._api() as api:
            response = await api.request(method, path, json=body)
        _check(response)
        return response

    async def create_company(self, name: str, cin: str) -> str:
        created = await self.request("POST", "/api/v1/companies", {"name": name, "cin": cin})
        return str(created.json()["id"])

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

    async def pause(self, role: str, index: int = 0) -> None:
        """Freeze one container of `role`: it keeps its memory and its connections."""
        self._paused.add((role, index))
        await asyncio.to_thread(self._replicas[role][index].get_wrapped_container().pause)

    async def resume(self, role: str, index: int = 0) -> None:
        """Let a frozen container go on, as if no time had passed for it."""
        await asyncio.to_thread(self._replicas[role][index].get_wrapped_container().unpause)
        self._paused.discard((role, index))

    @asynccontextmanager
    async def frozen_process(self, ports: Collection[int], role: str = "worker",
                             index: int = 0) -> AsyncIterator[None]:
        """Freeze only the process that owns these local TCP ports, such as the one of a
        database connection. The container's other processes go on."""
        container = self._replicas[role][index].get_wrapped_container()
        try:
            owners = await asyncio.to_thread(signal_owners, container, "SIGSTOP", ports)
            if len(owners) != 1:
                raise RuntimeError(f"one process was to be frozen, not {owners}")
            yield
        finally:
            await asyncio.to_thread(signal_owners, container, "SIGCONT", ports)

    async def stop_service(self, name: str) -> None:
        """Stop postgres, rabbitmq, redis or minio, as an operator would. Its data stays."""
        container = self._services[name].get_wrapped_container()
        self._stopped.add(name)
        await asyncio.to_thread(container.stop, timeout=_STOP_SECONDS)

    async def start_service(self, name: str) -> None:
        """Start a stopped service with the data it had. Returns when it serves."""
        await asyncio.to_thread(self._restart_service, name)
        self._stopped.discard(name)

    async def tidy(self) -> None:
        """Undo what the last scenario did, so the next one finds everything running
        and no Report left. Raises if a replica crashed or work will not end."""
        for role, index in sorted(self._paused):
            await self.resume(role, index)
        for service in sorted(self._stopped):
            await self.start_service(service)
        for role in _COMMANDS:
            await self.restore(role)
        await asyncio.to_thread(self._check_replicas)
        try:
            await hold_still(self._work_left, lambda left: left == (Queue(0, 0), 0),
                             seconds=3, timeout_s=_TIDY_SECONDS)
        except TimeoutError:  # a step that never ends, or waits to be sent again
            workers = [(role, index) for role in ("worker", "azure-worker")
                       for index in range(len(self._replicas[role]))]
            for role, index in workers:
                await self.kill(role, index)
            # Before a worker returns, or the relay would give it the same work again.
            await self.stores.forget_reports()
            await self.take_back_messages()
            await self.purge_queue()
            for role, _ in workers:
                await self.restore(role)
            await hold_still(self.stores.queue, lambda queue: queue.empty,
                             seconds=3, timeout_s=_TIDY_SECONDS)
        await self.stores.forget_reports()

    async def _work_left(self) -> tuple[Queue, int]:
        """The queue, and how many steps are open. Either alone may be empty while
        there is work: a worker can go on without its message, and a message may be for
        something other than a step."""
        [steps] = await self.stores.rows(
            "SELECT count(*) AS n FROM stage_run WHERE status IN ('queued', 'running')")
        return await self.stores.queue(), int(str(steps["n"]))

    async def purge_queue(self) -> None:
        """Lose every message waiting for a pipeline worker. One a worker already
        holds stays with it."""
        for queue in ("celery", *(LANE_QUEUES if self._lanes else ())):
            await asyncio.to_thread(
                execute, self._services["rabbitmq"].get_wrapped_container(),
                ("rabbitmqctl", "purge_queue", queue))

    async def take_back_messages(self) -> None:
        """Make RabbitMQ put back in the queue what a killed worker held. It closes
        every connection; those alive connect again. By itself it may do so
        within seconds, or not until heartbeats are missed: more than 150 s were seen."""
        await asyncio.to_thread(
            execute, self._services["rabbitmq"].get_wrapped_container(),
            ("rabbitmqctl", "close_all_connections", "the worker is gone"))

    async def run_in(self, role: str, *command: str, index: int = 0) -> str:
        """Run `command` in a container of `role`; returns what it prints."""
        return await asyncio.to_thread(
            execute, self._replicas[role][index].get_wrapped_container(), command)

    async def has_logged(self, role: str, text: str, index: int = 0, *,
                         since: datetime) -> bool:
        """Whether a container of `role` has logged `text` since then, by Docker's clock."""
        container = self._replicas[role][index].get_wrapped_container()
        return text.encode() in await asyncio.to_thread(
            container.logs, since=since.timestamp())

    async def steps(self, doc_id: str) -> list[dict[str, object]]:
        """The Report's `stage_run` rows, oldest first."""
        return await self.stores.steps(doc_id)

    async def logs(self) -> str:
        """The last lines of every container."""
        return await asyncio.to_thread(self._logs)

    async def until(self, predicate: Callable[[Snapshot], bool], timeout_s: float) -> float:
        """Wait until `predicate` holds; returns the seconds it took. Postgres may
        be down meanwhile. On timeout, says what the steps and containers did.
        Fails at once if a replica exited that no scenario killed."""
        async def read() -> Snapshot:
            await asyncio.to_thread(self._check_replicas)
            return Snapshot(
                await self.stores.query("SELECT * FROM stage_run ORDER BY created_at, id"),
                await self.stores.queue_if_known(),
                {str(run["doc_id"]) for run in await self.stores.query(
                    "SELECT doc_id FROM processing_run "
                    "WHERE finished_at IS NULL AND doc_id IS NOT NULL")})

        return await wait_for(
            read, predicate, timeout_s, logs=self._logs,
            transient=(OSError, asyncpg.PostgresError, asyncpg.InterfaceError,
                       docker.errors.APIError))

    # --- the API and the database, from the host -----------------------------

    @property
    def api_port(self) -> int:
        """Where the first API answers on this machine."""
        return host_port(self._replicas["api"][0].get_wrapped_container(), _API_PORT)

    def _api(self) -> "_LoggedIn":
        alive = next((c for c in self._replicas["api"] if _is_running(c)), None)
        if alive is None:
            raise RuntimeError("no API container is running")
        return _LoggedIn(alive, self.email)

    def _address_of(self, service: str, port: int) -> tuple[str, int]:
        container = self._services[service]
        return (container.get_container_host_ip(),
                host_port(container.get_wrapped_container(), port))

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
        container.with_exposed_ports(*service.host_ports)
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
            wait_until_ready(name, container, logged(container, ready))
        else:
            wait_until_ready(
                name, container, lambda: container.exec_run(list(ready)).exit_code == 0)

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
            "python", "-m", "tests.harness.processing.migrate", self.email, INVITEE_PASSWORD,
        )).start()
        wrapped = container.get_wrapped_container()
        if wrapped.wait(timeout=READY_SECONDS)["StatusCode"] != 0:
            raise RuntimeError(f"the migration failed\n{log_tail(wrapped)}")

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
            wait_until_ready(
                role, container, lambda: _answers(f"{_host_url(replica, _API_PORT)}/health"))
        else:
            wait_until_ready(role, container, logged(container, _READY_LOG[role]))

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

        def list_exited() -> Collection[str]:
            return {c.id for c in self._docker.containers.list(
                all=True, sparse=True,
                filters={"label": f"{LABEL}={self.id}", "status": ["exited", "dead"]})}

        if crashed := self._tracked.crashed(names, list_exited):
            raise ReplicaCrashed(
                f"exited without being killed: {', '.join(crashed)}\n{self._logs()}")

    def _logs(self) -> str:
        """The last lines of every container, the services' first."""
        named = [(name, service) for name, service in self._services.items()]
        named += [(f"{role} {index}", replica) for role, replicas in self._replicas.items()
                  for index, replica in enumerate(replicas)]
        return "\n".join(f"--- {name}\n{log_tail(container.get_wrapped_container())}"
                         for name, container in named)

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
                                  CONNECT_SECONDS)
            await authenticate(self._client, (self._email, INVITEE_PASSWORD))
        except BaseException:
            await self._client.aclose()
            raise
        return self._client

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()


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


def _is_running(container: DockerContainer) -> bool:
    container.reload()
    return container.status == "running"


def _host_url(container: DockerContainer, port: int) -> str:
    return (f"http://{container.get_container_host_ip()}:"
            f"{host_port(container.get_wrapped_container(), port)}")


def _check_from_inside(api: DockerContainer) -> None:
    ask = (f"import urllib.request; "
           f"urllib.request.urlopen('http://127.0.0.1:{_API_PORT}/health', timeout=5)")
    try:
        execute(api.get_wrapped_container(), ("python", "-c", ask))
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
        raise Refused(response)
