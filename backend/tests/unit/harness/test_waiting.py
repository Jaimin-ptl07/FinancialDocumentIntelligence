"""What the harness decides about its containers, without any container."""

import asyncio
import logging
import time

import httpx
import pytest

from tests.harness.processing.waiting import (
    Replicas,
    Snapshot,
    find_connection,
    raise_or_note,
    run_all,
    wait_for,
)


def _snapshot(status: str) -> Snapshot:
    return Snapshot([{"doc_id": "d", "stage_name": "ocr", "status": status, "error": None}])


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

    assert replicas.crashed({"a": "worker 0", "b": "worker 1"}, exited={"a"}) == []
    assert replicas.crashed({"a": "worker 0", "b": "worker 1"}, exited={"a", "b"}) == ["worker 1"]
    replicas.started("worker", "a")
    assert replicas.crashed({"a": "worker 0"}, exited={"a"}) == ["worker 0"]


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


async def test_waiting_outlasts_an_unreadable_database_and_says_so_at_the_end() -> None:
    async def read() -> Snapshot:
        raise ConnectionRefusedError("postgres is down")

    with pytest.raises(TimeoutError, match="(?s)postgres is down.*THE LOGS"):
        await _wait(read, 0.3)


async def test_waiting_stops_at_once_on_any_other_error() -> None:
    async def read() -> Snapshot:
        raise RuntimeError("worker 0 exited by itself")

    with pytest.raises(RuntimeError, match="worker 0 exited by itself"):
        await _wait(read, 60)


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
