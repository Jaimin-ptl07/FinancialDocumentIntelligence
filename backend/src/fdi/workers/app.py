"""The Celery application.

Prefork only. gevent/eventlet cannot parallelize CPU-bound stages (monkey-
patching makes only I/O yield), starve the broker heartbeat into redelivery,
and per Celery's docs cannot enforce time limits on blocking tasks. The pool is
set on the compose command line (`--pool=prefork`), not here -- to read it back
you need `docker compose ps --no-trunc`, since plain `docker compose ps`
truncates COMMAND to about 20 characters ("/bin/sh -c 'celery ...").

Note the asymmetry with worker_concurrency below, which is config-only and
deliberately absent from that command line. It is not an inconsistency: the pool
is FIXED (Global Constraint 5), so a CLI flag is not a competing source of truth
for it -- nothing suggests it is tunable. Concurrency IS tunable via
FDI_WORKER_CONCURRENCY, so a CLI flag there would silently win over the env var
and make it a lie.
"""

from typing import Any, Final

from celery import Celery, signals
from sentry_sdk.integrations.celery import CeleryIntegration

import fdi.infrastructure.db.models_registry  # noqa: F401  -- every ORM class on Base.metadata
from fdi.core.config import get_settings
from fdi.modules.documents.domain.lanes import SHARED_QUEUE, queues_beside_jobs
from fdi.observability.sentry import init_sentry, tag_celery_correlation_ids
from fdi.observability.tracing import instrument_libraries, setup_process_tracing

# Agent runs' queue (S6, design §15). Its own worker service consumes it
# (`-Q fdi.agent`, docker/compose.yml `agent-worker`); the pipeline worker
# consumes only the default queue, so a long investigation never occupies a
# slot an uploaded Report needs, and each pool has its own concurrency, time
# limits and memory limit.
AGENT_QUEUE: Final = "fdi.agent"
DEFAULT_QUEUE: Final = SHARED_QUEUE


def create_celery_app() -> Celery:
    """The Celery app, with its Settings-dependent configuration DEFERRED.

    Building the app reads no environment. Everything that needs Settings --
    the broker, the result backend, concurrency, time limits, Sentry and
    tracing -- runs in `_configure`, which Celery calls the first time
    anything reads `app.conf` (worker boot, a publish, binding a task). So
    `import fdi.workers.app` -- and `fdi.workers.tasks`, which every CLI that
    publishes imports -- works in a process without the FDI_
    environment, rather than failing with a Settings ValidationError at import
    (#150). Production is unchanged: the worker reads its conf at boot, before
    it forks or runs a task, so Sentry and tracing are still up first.
    """
    app = Celery("fdi")
    # A plain callable, NOT `app.on_configure.connect(...)`: Celery calls a
    # non-Signal `on_configure` directly (its pre-4.0 form, still supported in
    # Celery._load_config), so a bad environment RAISES. A Signal receiver's
    # exception is only logged by Signal.send -- the worker would then boot on
    # Celery's defaults (broker amqp://localhost, prefetch 4, acks early).
    app.on_configure = lambda: _configure(app)
    # Lazy, NOT force=True. force=True discovers immediately, which imports
    # fdi.workers.tasks from inside this module's own body -- while `app` below is
    # still an unbound name. tasks.py does `from fdi.workers.app import app` to
    # reach the decorator, so that is a circular import, and it is fatal:
    #
    #   ImportError: cannot import name 'app' from partially initialized module
    #   'fdi.workers.app' (most likely due to a circular import)
    #
    # Nothing catches it -- Celery's find_related_module (loaders/base.py:271)
    # excepts ModuleNotFoundError, and a circular import raises its parent class,
    # plain ImportError. `import fdi.workers.app` then fails outright and
    # `celery -A fdi.workers.app` cannot boot. Deferring is the whole reason
    # `force` defaults to False: discovery runs on the `import_modules` signal at
    # worker boot, when `app` exists. Pinned by test_task_discovery_is_deferred.
    app.autodiscover_tasks(["fdi.workers"])
    return app


def _configure(app: Celery) -> None:
    """The app's `on_configure` hook: everything that needs Settings."""
    settings = get_settings()
    # Worker-side error monitoring before anything can fail: the Celery
    # integration wraps the task tracer, and the prerun tagging is what carries
    # each task's correlation_id kwarg onto its events (see obs/sentry.py for
    # why the kwarg, not the contextvar). Both inert when the DSN is unset.
    sentry_on = init_sentry(settings.sentry_dsn, CeleryIntegration(), tracing=True)
    if sentry_on:
        tag_celery_correlation_ids()
    # S10 (ADR-0015): OpenTelemetry spans for tasks, Postgres, httpx and the
    # agent runtime, exported by Sentry and (O3, ADR-0024) by Langfuse when
    # it is configured -- either one turns tracing on. Instrumented again in
    # each prefork child: instrumentation patches modules per process (the
    # Langfuse batch processor re-creates its export thread after fork).
    if setup_process_tracing("fdi-worker", sentry_active=sentry_on, celery=True):
        signals.worker_process_init.connect(
            lambda **_: instrument_libraries(celery=True), weak=False)
    # A config SOURCE, not `app.conf.update(...)`: this runs inside Celery's
    # own _load_config, where touching `conf` would re-enter it. Celery reads
    # the source right after this hook returns.
    app.config_from_object({
        "broker_url": settings.broker_url,
        "result_backend": settings.result_backend,
        # Single source of truth for concurrency. The compose worker command
        # deliberately carries NO --concurrency flag: a CLI flag silently wins over
        # config, which would make FDI_WORKER_CONCURRENCY look configurable while
        # doing nothing.
        "worker_concurrency": settings.worker_concurrency,
        "task_acks_late": True,
        "task_reject_on_worker_lost": True,
        "worker_prefetch_multiplier": 1,
        "worker_max_tasks_per_child": 50,
        "broker_connection_retry_on_startup": True,
        # A worker that lost RabbitMQ keeps trying. By default it stops for good after
        # 100 tries, and at once when only its channel failed.
        "broker_connection_max_retries": None,
        "broker_channel_error_retry": True,
        # A publisher does not: it gives up within seconds, and the outbox or the
        # step's own row is sent by the relay. Each connection attempt takes up to
        # `broker_connection_timeout` (4 s).
        "broker_transport_options": {
            "max_retries": 1, "interval_start": 0, "interval_step": 0.2, "interval_max": 0.2},
        "task_publish_retry_policy": {
            "max_retries": 1, "interval_start": 0, "interval_step": 0.2, "interval_max": 0.2},
        "task_serializer": "json",
        "result_serializer": "json",
        "accept_content": ["json"],
        "timezone": "UTC",
        "enable_utc": True,
        # Nothing reads a task's result, and keeping one would make publishing
        # depend on Redis.
        "task_ignore_result": True,
        "task_default_queue": DEFAULT_QUEUE,
        # Routing is publisher-side: whoever sends `fdi.run_agent` (the API's
        # outbox fast path, the relay) reads this and puts it on AGENT_QUEUE.
        "task_routes": {"fdi.run_agent": {"queue": AGENT_QUEUE}},
        # A backstop above every run's wall-clock budget, which ends a run
        # cleanly first. The soft limit raises inside the task -- the run is
        # then marked failed with its checkpoint kept, so it can be resumed.
        "task_annotations": {"fdi.run_agent": {
            "soft_time_limit": settings.agent_soft_time_limit_seconds,
            "time_limit": settings.agent_time_limit_seconds,
        }},
    })


def _read_the_queues_of_steps(instance: Any, **_: object) -> None:
    """Have the worker that was told to read the default queue read those of the steps too.
    Here and not in its command, as it depends on a setting which ones (`domain/lanes.py`)."""
    queues = instance.app.amqp.queues
    if DEFAULT_QUEUE in queues.consume_from:
        queues.select([*queues.consume_from,
                       *queues_beside_jobs(split=get_settings().split_lanes)])


signals.celeryd_after_setup.connect(_read_the_queues_of_steps, weak=False)

app = create_celery_app()
