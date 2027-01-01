"""The Celery app's configuration.

Every assertion here pins a setting whose Celery DEFAULT is wrong for
multi-minute document stages. That is the point of the file: the defaults are
reasonable for sub-second web tasks and quietly destructive for ours, so what
needs guarding is not the code, it is the drift back to the default.
"""

import os
from collections.abc import Iterator

import pytest

from tests.conftest import TEST_SIGNING_SECRET

REQUIRED_ENV = {
    "FDI_DATABASE_URL": "postgresql+asyncpg://u:p@h:5432/db",
    "FDI_BROKER_URL": "amqp://guest:guest@h:5672/%2F",
    "FDI_RESULT_BACKEND": "redis://h:6379/0",
    "FDI_S3_ENDPOINT": "h:9000",
    "FDI_S3_ACCESS_KEY": "ak",
    "FDI_S3_SECRET_KEY": "sk",
    "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
}


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Pin the entire FDI_ namespace, not merely the vars this file needs.

    Setting only REQUIRED_ENV leaves the developer's own FDI_ vars live, and two
    of them break these tests for reasons having nothing to do with the code:

    * `FDI_WORKER_CONCURRENCY=9` exported -> `worker_concurrency == 2` fails
      with `assert 9 == 2`. It is a *legitimate* var to have exported, which is
      what makes this nasty: the developer is not doing anything wrong.
    * ANY unknown FDI_ var exported -> Task 6's validator scans os.environ and
      rejects it, so `Settings()` raises ValidationError before a single
      assertion runs. `delenv` over a known list cannot fix this one -- the
      whole premise is that the name is not known in advance. Only clearing the
      prefix does.

    Both measured against tests/unit/test_config.py, which has this same hole.
    """
    for key in [k for k in os.environ if k.upper().startswith("FDI_")]:
        monkeypatch.delenv(key)
    for k, v in REQUIRED_ENV.items():
        monkeypatch.setenv(k, v)
    from fdi.core.config import get_settings

    get_settings.cache_clear()
    yield
    # get_settings is an lru_cache, and monkeypatch restores the ENVIRONMENT --
    # not the object already built from it. Without this teardown the Settings
    # made by test_worker_concurrency_honours_the_env_var (concurrency=7)
    # outlives the var that produced it and is served to the next caller of
    # get_settings() in any later test FILE.
    get_settings.cache_clear()


def test_celery_app_config() -> None:
    from fdi.workers.app import create_celery_app

    app = create_celery_app()

    # Task loss on worker death is unacceptable for multi-minute stages.
    assert app.conf.task_acks_late is True
    # Long tasks + prefetch>1 = head-of-line blocking.
    assert app.conf.worker_prefetch_multiplier == 1
    # Bounds memory drift; prefork COW is defeated by CPython refcounting.
    assert app.conf.worker_max_tasks_per_child == 50
    assert app.conf.task_reject_on_worker_lost is True
    # Explicit: silences a CPendingDeprecationWarning in Celery 6.
    assert app.conf.broker_connection_retry_on_startup is True
    assert app.conf.broker_url == REQUIRED_ENV["FDI_BROKER_URL"]
    assert app.conf.result_backend == REQUIRED_ENV["FDI_RESULT_BACKEND"]
    # Concurrency must come from config, not a CLI flag -- otherwise
    # FDI_WORKER_CONCURRENCY looks configurable while being silently overridden.
    assert app.conf.worker_concurrency == 2


def test_a_worker_never_gives_up_on_its_broker() -> None:
    """One whose RabbitMQ connection was reset stopped for good, and so did every
    Report."""
    from fdi.workers.app import create_celery_app

    conf = create_celery_app().conf
    assert conf.broker_connection_retry is True
    assert not conf.broker_connection_max_retries, "Celery's default is to stop after 100"
    assert conf.broker_channel_error_retry is True


def test_publishing_to_a_broker_that_is_down_fails_within_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whoever publishes holds the dispatch lane, and may be an upload."""
    import time

    from kombu.exceptions import OperationalError

    from fdi.workers.app import create_celery_app

    monkeypatch.setenv("FDI_BROKER_URL", "amqp://guest:guest@127.0.0.1:1/%2F")
    app = create_celery_app()

    @app.task(name="fdi.test_no_broker", shared=False)
    def no_broker() -> None:
        return None

    began = time.monotonic()
    with pytest.raises(OperationalError):
        no_broker.apply_async()
    assert time.monotonic() - began < 5


def test_the_step_task_takes_what_the_dispatcher_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    """`**options` would swallow a misspelled name: pinned on the message itself."""
    from fdi.modules.documents.services.dispatching import STEP_QUEUE
    from fdi.workers.tasks import run_step_task

    sent: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(run_step_task.app.amqp, "send_task_message",
                        lambda producer, name, message, **options: sent.append(
                            (name, {**message.headers, **options})))
    run_step_task.apply_async(args=["s1"], kwargs={"correlation_id": "c"}, queue=STEP_QUEUE,
                              time_limit=7)
    [(name, message)] = sent
    assert name == "fdi.run_step"
    assert message["timelimit"] == [7, None]
    assert getattr(message["queue"], "name", message["queue"]) == "celery"
    assert run_step_task.ignore_result is True
    # Postgres is the queue. Delivered again at once, a message that kills its process
    # before the step is claimed would do so for ever: no attempt is counted.
    assert run_step_task.acks_late is True
    assert run_step_task.reject_on_worker_lost is False


def test_agent_runs_have_their_own_queue_and_time_limits() -> None:
    """S6, design §15: research must never take a slot ingestion needs.
    Routing is publisher-side, so the API and the relay put `fdi.run_agent`
    on AGENT_QUEUE; the pipeline worker consumes only the default queue."""
    from fdi.workers.app import AGENT_QUEUE, DEFAULT_QUEUE, create_celery_app

    app = create_celery_app()
    assert app.conf.task_default_queue == DEFAULT_QUEUE == "celery"
    assert app.conf.task_routes == {"fdi.run_agent": {"queue": AGENT_QUEUE}}
    assert AGENT_QUEUE == "fdi.agent"
    limits = app.conf.task_annotations["fdi.run_agent"]
    assert limits == {"soft_time_limit": 1_200, "time_limit": 1_260}
    # The backstop sits above the run's own wall-clock budget (900 s).
    assert limits["soft_time_limit"] > 900


def test_compose_runs_each_pool_on_its_own_queue() -> None:
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker" / "compose.yml").read_text(
        encoding="utf-8")
    worker = compose[compose.index("\n  worker:"):compose.index("\n  agent-worker:")]
    agent = compose[compose.index("\n  agent-worker:"):compose.index("\n  outbox-relay:")]
    assert "- -Q\n      - celery\n" in worker
    assert "- -Q\n      - fdi.agent\n" in agent
    assert "fdi-agent setup-checkpoints" in compose  # the deploy step
    assert 'command: ["fdi-agent", "relay"]' in compose


def test_compose_services_come_back_after_a_crash_or_a_recreate() -> None:
    """#173: Milvus and etcd stayed down after a crash. RabbitMQ keeps its
    queues under its hostname, which Docker otherwise makes up anew for every
    container: each recreate started an empty broker beside the old data."""
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker" / "compose.yml").read_text(
        encoding="utf-8")
    rabbitmq = compose[compose.index("\n  rabbitmq:"):compose.index("\n  migrate:")]
    etcd = compose[compose.index("\n  etcd:"):compose.index("\n  milvus:")]
    milvus = compose[compose.index("\n  milvus:"):compose.index("\n  frontend:")]
    assert "\n    hostname: rabbitmq\n" in rabbitmq
    assert "\n    restart: unless-stopped\n" in etcd
    assert "\n    restart: unless-stopped\n" in milvus


def test_every_product_service_comes_back_after_it_stops() -> None:
    """`fdi-worker-1` exited when its RabbitMQ connection was reset, and stayed down."""
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker" / "compose.yml").read_text(
        encoding="utf-8")
    for service, following in (("api", "worker"), ("worker", "agent-worker"),
                               ("agent-worker", "outbox-relay"), ("outbox-relay", "etcd")):
        block = compose[compose.index(f"\n  {service}:\n"):compose.index(f"\n  {following}:\n")]
        assert "\n    restart: unless-stopped\n" in block, service


def test_task_discovery_is_deferred_not_forced() -> None:
    """`force=True` is not a stronger version of this call. It is a circular import.

    `app.py` ends with a module-level `app = create_celery_app()`, and `tasks.py`
    must do `from fdi.workers.app import app` to reach the decorator. `force=True`
    discovers IMMEDIATELY, so it imports `fdi.workers.tasks` while `fdi.workers.app`
    is still executing its own module body -- before the name `app` is ever bound.
    Measured, with a tasks.py present:

        ImportError: cannot import name 'app' from partially initialized module
        'fdi.workers.app' (most likely due to a circular import)

    and nothing swallows it. Celery's `find_related_module` (loaders/base.py:271)
    catches only `ModuleNotFoundError`; a circular import raises a plain
    `ImportError`, which is its PARENT class, so the `except` does not match. So
    `import fdi.workers.app` fails outright -- meaning `celery -A fdi.workers.app`
    cannot boot at all. It is a loud failure, not a silent one, but it is total.

    Lazy -- the default, and the reason `force` defaults to False -- is what makes
    tasks.py importable: discovery is deferred onto the `import_modules` signal and
    runs at `loader.import_default_modules()`, i.e. worker boot, by which time `app`
    is bound. Verified that the task genuinely registers that way; deferring must
    not quietly become never, or we trade an ImportError for `Received unregistered
    task of type 'fdi.ping_job'`.

    This asserts the deferral on the REAL app: `force=True` returns before ever
    connecting the signal, so the listener is absent.
    """
    from celery import signals

    from fdi.workers.app import create_celery_app

    app = create_celery_app()

    assert signals.import_modules.has_listeners(app), (
        "autodiscover_tasks() did not defer -- it discovered eagerly. That "
        "imports fdi.workers.tasks during fdi.workers.app's own module body, "
        "which is a circular import: tasks.py does `from fdi.workers.app import "
        "app` and `app` is not bound yet."
    )


def test_worker_concurrency_honours_the_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FDI_WORKER_CONCURRENCY", "7")
    from fdi.core.config import get_settings

    get_settings.cache_clear()
    from fdi.workers.app import create_celery_app

    assert create_celery_app().conf.worker_concurrency == 7


def test_building_the_app_reads_no_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """#150: Settings are read when the app CONFIGURES (its first conf read --
    the worker's boot, a publish), not when it is built. `fdi.workers.app`
    builds its app at import, so an eager read made every importer of
    `fdi.workers.tasks` -- the `fdi-agent` CLI's pure helpers included --
    fail with a ValidationError in a process without the FDI_ environment."""
    from pydantic import ValidationError

    from fdi.core.config import get_settings
    from fdi.workers.app import create_celery_app

    for key in REQUIRED_ENV:
        monkeypatch.delenv(key)
    get_settings.cache_clear()

    app = create_celery_app()  # no ValidationError: nothing read yet
    with pytest.raises(ValidationError):
        _ = app.conf.broker_url


def test_publishing_a_task_never_touches_the_result_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A result nobody reads must not make Redis necessary: with results kept,
    publishing first subscribes to the task's result channel and so fails
    while Redis is down."""
    from fdi.workers.app import create_celery_app

    app = create_celery_app()
    app.conf.broker_url = "memory://"

    @app.task(name="fdi.test_publish_only", shared=False)
    def publish_only() -> None:
        return None

    def redis_is_down(*_: object) -> None:
        raise ConnectionError("Redis is down")

    monkeypatch.setattr(app.backend, "on_task_call", redis_is_down)
    publish_only.apply_async()
