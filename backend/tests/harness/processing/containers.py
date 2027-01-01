"""Waiting for a container, reading it and running commands in it."""

import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import datetime

import docker.errors
from docker.models.containers import Container

# Generous: on a slow disk RabbitMQ alone can take over two minutes the first time.
READY_SECONDS = 300.0
_POLL_SECONDS = 0.2
_LOG_LINES = 40


def wait_until_ready(name: str, container: Container, ready: Callable[[], bool]) -> None:
    deadline = time.monotonic() + READY_SECONDS
    while True:
        # Either may fail because it is not running yet or Docker is slow.
        with suppress(docker.errors.APIError, OSError):
            if ready():
                return
        with suppress(docker.errors.APIError, OSError):
            container.reload()
            if container.status == "exited":
                raise RuntimeError(f"{name} exited while starting\n{log_tail(container)}")
        if time.monotonic() > deadline:
            raise RuntimeError(
                f"{name} is not ready after {READY_SECONDS:.0f} s\n{log_tail(container)}")
        time.sleep(_POLL_SECONDS)


def logged(container: Container, text: bytes) -> Callable[[], bool]:
    """Whether it has logged `text` since it last started: a restart keeps the log."""
    container.reload()
    since = datetime.fromisoformat(container.attrs["State"]["StartedAt"]).timestamp()
    return lambda: text in container.logs(since=since)


def log_tail(container: Container) -> str:
    """Its last lines. Never raises: it is read to explain another error."""
    try:
        return str(container.logs(tail=_LOG_LINES).decode(errors="replace"))
    except Exception as exc:
        return f"logs cannot be read: {exc!r}"


def execute(container: Container, command: Sequence[str]) -> str:
    """Run `command` in it; returns what it prints."""
    result = container.exec_run(list(command))
    output = str(result.output.decode(errors="replace"))
    if result.exit_code != 0:
        raise RuntimeError(f"{' '.join(command)[:80]} exited {result.exit_code}\n{output}")
    return output


def host_port(container: Container, port: int) -> int:
    """Where the host reaches `port`. Looked up each time: Docker gives a restarted
    container another one."""
    container.reload()
    published = container.ports.get(f"{port}/tcp")
    if not published:
        raise ConnectionError(f"{container.name} is not running")
    return int(published[0]["HostPort"])
