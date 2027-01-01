"""How the harness waits for, reads and configures its containers, with made-up ones."""

import docker.errors
import pytest

from tests.harness.processing import containers
from tests.harness.processing.containers import log_tail, wait_until_ready
from tests.harness.processing.environment import STEP_LEASE_SECONDS, product_env


class _Container:
    """A Docker container whose reloads fail as often as told."""

    def __init__(self, status: str = "running", *, lost_reloads: int = 0) -> None:
        self.status = status
        self._lost_reloads = lost_reloads

    def reload(self) -> None:
        if self._lost_reloads:
            self._lost_reloads -= 1
            raise docker.errors.APIError("Docker is slow")

    def logs(self, **_: object) -> bytes:
        return b"its last words"


class _Gone(_Container):
    def logs(self, **_: object) -> bytes:
        raise docker.errors.NotFound("no such container")


# --- waiting and logs --------------------------------------------------------


def test_waiting_outlasts_a_reload_that_docker_did_not_answer() -> None:
    asked = iter([False, False, True])
    wait_until_ready("worker", _Container(lost_reloads=1), lambda: next(asked))


def test_a_container_that_exits_while_starting_fails_at_once_with_its_log() -> None:
    with pytest.raises(RuntimeError, match="(?s)worker exited while starting.*its last words"):
        wait_until_ready("worker", _Container("exited"), lambda: False)


def test_a_container_that_is_never_ready_fails_even_when_docker_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(containers, "READY_SECONDS", 0.3)
    with pytest.raises(RuntimeError, match="(?s)not ready.*logs cannot be read"):
        wait_until_ready("worker", _Gone(lost_reloads=1000), lambda: False)


def test_logs_that_cannot_be_read_never_replace_the_real_error() -> None:
    assert log_tail(_Container()) == "its last words"
    assert log_tail(_Gone()).startswith("logs cannot be read: ")
    assert log_tail(None).startswith("logs cannot be read: ")


# --- what a product container may know ----------------------------------------


def test_a_scenario_may_change_an_ordinary_setting() -> None:
    env = product_env("http://fake", {"FDI_WORKER_CONCURRENCY": "1"})
    assert env["FDI_WORKER_CONCURRENCY"] == "1"
    assert env["FDI_GPT_ENDPOINT"] == "http://fake"


def test_steps_have_a_shorter_lease_of_their_own() -> None:
    env = product_env("http://fake", {})
    assert env["FDI_STEP_LEASE_SECONDS"] == str(STEP_LEASE_SECONDS) == "30"
    assert product_env("http://fake", {"FDI_STEP_LEASE_SECONDS": "60"})[
        "FDI_STEP_LEASE_SECONDS"] == "60"


@pytest.mark.parametrize("name", [
    "FDI_GPT_ENDPOINT", "FDI_MILVUS_URI", "HARNESS_VECTORS_URL", "PYTHON_DOTENV_DISABLED",
    "FDI_DATABASE_URL", "FDI_BROKER_URL", "FDI_RESULT_BACKEND",
    "FDI_S3_ENDPOINT", "FDI_S3_PUBLIC_ENDPOINT", "FDI_S3_ACCESS_KEY", "FDI_S3_SECRET_KEY",
])
def test_a_scenario_cannot_point_a_container_at_another_service(name: str) -> None:
    with pytest.raises(ValueError, match=name):
        product_env("http://fake", {name: "elsewhere"})
