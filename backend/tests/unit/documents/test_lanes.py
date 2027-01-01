"""Which lane a step is in, and the worker that reads its queue (E2 spec §4.5)."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import fdi.workers.composition  # noqa: F401  -- registers every step
from fdi.modules.documents import REGISTRY, DispatchLimits
from fdi.modules.documents.domain.lanes import Lanes, queues_beside_jobs
from tests.unit.test_celery_app import _env  # noqa: F401  -- every setting it needs, no other

REPO = Path(__file__).resolve().parents[4]
AZURE = {"ocr", "semantic", "fog_mapping"}


def test_without_the_setting_every_step_shares_one_queue_and_one_limit() -> None:
    lanes = Lanes()
    assert {(lanes.of(s).queue, lanes.of(s).limit) for s in REGISTRY.all()} == {("celery", 2)}
    assert len(lanes.all()) == 1


def test_the_steps_that_wait_for_azure_have_a_queue_and_a_limit_of_their_own() -> None:
    lanes = Lanes(split=True)
    found = {s: (lanes.of(s).queue, lanes.of(s).limit) for s in REGISTRY.all()}
    assert {s for s, lane in found.items() if lane == ("fdi.azure", 2)} == AZURE
    assert {lane for s, lane in found.items() if s not in AZURE} == {("fdi.steps", 2)}


def test_the_settings_decide(monkeypatch: pytest.MonkeyPatch) -> None:
    from fdi.core.config import Settings

    assert DispatchLimits.from_settings(Settings()).lanes == Lanes()
    monkeypatch.setenv("FDI_SPLIT_LANES", "true")
    monkeypatch.setenv("FDI_STEP_LIMIT_AZURE", "3")
    monkeypatch.setenv("FDI_STEP_LIMIT_STEPS", "4")
    lanes = DispatchLimits.from_settings(Settings()).lanes
    assert [(lane.queue, lane.limit) for lane in lanes.all()] == [
        ("fdi.azure", 3), ("fdi.steps", 4)]


# --- who reads the queues ---


def _reads(monkeypatch: pytest.MonkeyPatch, *named: str, split: bool) -> set[str]:
    """The queues of a worker started with `-Q named`."""
    from celery import signals

    from fdi.core.config import get_settings
    from fdi.workers.app import create_celery_app

    monkeypatch.setenv("FDI_SPLIT_LANES", str(split).lower())
    get_settings.cache_clear()
    try:
        app = create_celery_app()
        app.amqp.queues.select(named)
        signals.celeryd_after_setup.send(
            sender="worker@host", instance=SimpleNamespace(app=app), conf=app.conf)
        return set(app.amqp.queues.consume_from)
    finally:
        get_settings.cache_clear()


def test_without_lanes_one_worker_reads_what_they_left(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reads(monkeypatch, "celery", split=False) == {"celery", "fdi.azure", "fdi.steps"}


def test_with_lanes_it_leaves_azures_queue_to_the_other_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It goes on reading `celery`, with the API's jobs and what was sent before."""
    assert _reads(monkeypatch, "celery", split=True) == {"celery", "fdi.steps"}
    assert _reads(monkeypatch, "fdi.azure", split=True) == {"fdi.azure"}


@pytest.mark.parametrize("split", [False, True])
def test_the_agents_worker_reads_no_steps(monkeypatch: pytest.MonkeyPatch, split: bool) -> None:
    assert _reads(monkeypatch, "fdi.agent", split=split) == {"fdi.agent"}
    laptop = _reads(monkeypatch, "celery", "fdi.agent", split=split)
    assert laptop == {"celery", "fdi.agent", *queues_beside_jobs(split=split)}


def test_an_added_queue_is_declared_as_a_publisher_declares_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RabbitMQ refuses a queue that is declared twice in different ways."""
    from fdi.workers.app import create_celery_app

    def declared(name: str) -> tuple[object, ...]:
        queue = create_celery_app().amqp.queues[name]
        return queue.name, queue.exchange.name, queue.routing_key, queue.durable

    _reads(monkeypatch, "celery", split=False)
    assert declared("fdi.azure") == ("fdi.azure", "fdi.azure", "fdi.azure", True)


@pytest.mark.parametrize("name", ["compose.yml", "compose.prod.yml", "compose.laptop.yml"])
def test_every_compose_file_has_the_worker_for_azure_behind_its_profile(name: str) -> None:
    text = (REPO / "docker" / name).read_text(encoding="utf-8")
    service = re.search(r"^  azure-worker:\n((?:    .*\n|\n)+)", text, re.MULTILINE)
    assert service is not None
    assert "profiles: [lanes]" in service[1] or name == "compose.laptop.yml"
