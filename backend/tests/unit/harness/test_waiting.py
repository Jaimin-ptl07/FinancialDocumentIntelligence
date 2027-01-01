"""What the harness decides about its containers, without any container."""

import asyncio
import itertools
import logging
import time
from collections.abc import Awaitable, Callable

import httpx
import pytest

from tests.harness.processing.waiting import (
    Queue,
    Replicas,
    Snapshot,
    Unreadable,
    find_connection,
    hold_still,
    raise_or_note,
    run_all,
    wait_for,
)


def _snapshot(status: str) -> Snapshot:
    return Snapshot([{"doc_id": "d", "stage_name": "ocr", "status": status, "error": None}],
                    Queue(0, 0))


async def _wait(read: object, timeout_s: float) -> float:
    return await wait_for(read, lambda s: s.latest("d", "ocr") == "done",  # type: ignore[arg-type]
                          timeout_s, transient=(OSError,), logs=lambda: "THE LOGS")


# --- replicas ----------------------------------------------------------------


def test_only_a_killed_replica_is_restarted_and_the_first_one_first() -> None:
    replicas = Replicas()
    replicas.killed("worker", "b")
    replicas.killed("worker", "a")

    assert replicas.to_restart("worker") == "b"
    assert replicas.to_restart("api") is None
    replicas.started("worker", "b")
    assert replicas.to_restart("worker") == "a"


def test_a_replica_that_exited_without_being_killed_has_crashed() -> None:
    replicas = Replicas()
    replicas.killed("worker", "a")

    names = {"a": "worker 0", "b": "worker 1"}
    assert replicas.crashed(names, lambda: {"a"}) == []
    assert replicas.crashed(names, lambda: {"a", "b"}) == ["worker 1"]
    replicas.started("worker", "a")
    assert replicas.crashed(names, lambda: {"a"}) == ["worker 0"]


def test_a_replica_killed_while_the_containers_are_listed_has_not_crashed() -> None:
    replicas = Replicas()

    def listing() -> set[str]:
        replicas.killed("worker", "a")
        return {"a"}

    assert replicas.crashed({"a": "worker 0"}, listing) == []


def test_a_replica_started_while_the_containers_are_listed_has_not_crashed() -> None:
    replicas = Replicas()
    replicas.killed("worker", "a")

    def listing() -> set[str]:
        replicas.started("worker", "a")
        return {"a"}  # as it was a moment before

    assert replicas.crashed({"a": "worker 0"}, listing) == []


# --- waiting for a state -----------------------------------------------------


async def test_waiting_returns_when_the_state_is_reached() -> None:
    states = iter(["running", "done"])

    async def read() -> Snapshot:
        return _snapshot(next(states))

    assert 0 < await _wait(read, 5) < 5


async def test_a_state_seen_after_the_deadline_does_not_count() -> None:
    async def read() -> Snapshot:
        await asyncio.sleep(0.2)
        return _snapshot("done")

    with pytest.raises(TimeoutError, match="d ocr: done"):
        await _wait(read, 0.1)


async def test_a_database_unreadable_to_the_end_is_not_a_state_that_was_not_reached() -> None:
    async def read() -> Snapshot:
        raise ConnectionRefusedError("postgres is down")

    with pytest.raises(Unreadable, match="(?s)postgres is down.*THE LOGS"):
        await _wait(read, 0.3)


async def test_a_queue_nobody_could_read_is_not_a_state_that_was_not_reached() -> None:
    async def read() -> Snapshot:
        return Snapshot(_snapshot("running").steps, None)

    with pytest.raises(Unreadable, match="RabbitMQ cannot be read"):
        await _wait(read, 0.3)


async def test_waiting_stops_at_once_on_any_other_error() -> None:
    async def read() -> Snapshot:
        raise RuntimeError("worker 0 exited by itself")

    with pytest.raises(RuntimeError, match="worker 0 exited by itself"):
        await _wait(read, 60)


# --- a state that holds ------------------------------------------------------


def _states(*states: str) -> Callable[[], Awaitable[str]]:
    left = iter(states)
    last = states[-1]

    async def read() -> str:
        return next(left, last)

    return read


async def test_a_state_that_holds_is_returned() -> None:
    state = await hold_still(_states("busy", "idle"), lambda s: s == "idle", seconds=0.3,
                             timeout_s=5)
    assert state == "idle"


async def test_a_moment_between_two_steps_is_not_the_end() -> None:
    steps = _states("idle", "busy", "idle", "busy", "idle again")
    state = await hold_still(steps, lambda s: s.startswith("idle"), seconds=0.3, timeout_s=10)
    assert state == "idle again"


async def test_a_quiet_state_that_still_changes_does_not_hold() -> None:
    count = itertools.count()

    async def read() -> int:
        return next(count)

    with pytest.raises(TimeoutError, match="does not settle"):
        await hold_still(read, lambda _: True, seconds=0.5, timeout_s=1)


# --- a connection to the API -------------------------------------------------


def _client(*answers: int | None) -> httpx.AsyncClient:
    """Answers with these statuses in turn; None is a connection that hangs."""
    left = iter(answers)

    def answer(request: httpx.Request) -> httpx.Response:
        status = next(left)
        if status is None:
            raise httpx.ReadTimeout("hangs", request=request)
        return httpx.Response(status)

    return httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://api")


async def test_a_lost_connection_is_retried_and_the_retries_are_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    checks: list[int] = []
    with caplog.at_level(logging.WARNING):
        await find_connection(_client(None, None, 200), lambda: checks.append(1), timeout_s=5)

    assert len(checks) == 2
    assert "2 connection(s)" in caplog.text


async def test_a_good_connection_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    await find_connection(_client(200), lambda: None, timeout_s=5)
    assert caplog.text == ""


async def test_an_unhealthy_api_is_not_a_good_connection() -> None:
    with pytest.raises(RuntimeError, match="503"):
        await find_connection(_client(503, 200), lambda: None, timeout_s=5)


async def test_an_api_that_does_not_answer_inside_either_fails_at_once() -> None:
    def check() -> None:
        raise RuntimeError("the API does not answer")

    with pytest.raises(RuntimeError, match="does not answer"):
        await find_connection(_client(None, 200), check, timeout_s=5)


async def test_a_connection_that_never_works_gives_up() -> None:
    def hangs(request: httpx.Request) -> httpx.Response:
        time.sleep(0.05)
        raise httpx.ReadTimeout("hangs", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(hangs), base_url="http://api")
    with pytest.raises(httpx.ReadTimeout):
        await find_connection(client, lambda: None, timeout_s=0.1)


# --- cleaning up -------------------------------------------------------------


def test_every_action_is_attempted_and_the_errors_are_returned() -> None:
    done: list[str] = []

    def fails() -> None:
        raise ValueError("stuck")

    def is_gone() -> None:
        raise KeyError("no such container")

    errors = run_all([fails, is_gone, lambda: done.append("last")], ignore=KeyError)

    assert done == ["last"]
    assert [repr(e) for e in errors] == ["ValueError('stuck')"]


def test_cleanup_errors_are_raised_but_never_replace_the_error_of_the_test() -> None:
    raise_or_note("cleanup", [], None)
    with pytest.raises(ExceptionGroup, match="cleanup"):
        raise_or_note("cleanup", [ValueError("stuck")], None)

    own = AssertionError("the test's own")
    raise_or_note("cleanup", [ValueError("stuck")], own)
    assert "stuck" in own.__notes__[0]
