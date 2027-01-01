"""jobs: API jobs, their admission, the transactional outbox, dispatch and leases
(T5, T7, S6, ADR-0010).

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `router` directly).

The names load on first use (PEP 562), not when the package is imported. Lower
modules' repositories read `fdi.modules.jobs.models` for Option-1 joins (llmops
counts an eval's jobs; usage joins spend to jobs). Importing that file runs this
`__init__` first. If `__init__` loaded `limits` and `submission` eagerly, they would
import usage (and through it llmops) while that module is still half-initialised:
an import cycle. Loading lazily keeps `import fdi.modules.jobs.models` light, and
the public names stay the same.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fdi.modules.jobs.dependencies import (
        DispatcherDep,
        FactsDispatcherDep,
        JobDispatcherDep,
        RateLimitsDep,
    )
    from fdi.modules.jobs.dispatch import FactProjectionDispatcher, StageDispatcher
    from fdi.modules.jobs.leases import LeaseKeeper, LeaseThread, renewal_interval
    from fdi.modules.jobs.limits import (
        EXPOSED_HEADERS,
        UPLOADS,
        RateLimits,
        admit_upload,
        refund,
        set_quota_headers,
    )
    from fdi.modules.jobs.outbox import (
        STALE_SWEEPERS,
        TOPIC_AGENT_RUN,
        TOPIC_API_JOB,
        OutboxDispatcher,
        OutboxPublisher,
        StaleSweeperRegistry,
        agent_run_message,
        api_job_message,
        publish_pending,
        register_stale_sweeper,
        sweep_stale,
        sweep_stale_jobs,
    )
    from fdi.modules.jobs.repository import (
        JobRepository,
        LeaseLost,
        OutboxRepository,
        stale_heartbeat,
    )
    from fdi.modules.jobs.schemas import JobAccepted, JobView, api_job_view
    from fdi.modules.jobs.service import (
        JOB_HANDLERS,
        JobHandlerRegistry,
        JobRef,
        JobRejected,
        JobRuntime,
        execute_job,
    )
    from fdi.modules.jobs.submission import submit_job

# Public name -> the jobs file that defines it.
_EXPORTS: dict[str, str] = {
    "DispatcherDep": "fdi.modules.jobs.dependencies",
    "FactsDispatcherDep": "fdi.modules.jobs.dependencies",
    "JobDispatcherDep": "fdi.modules.jobs.dependencies",
    "RateLimitsDep": "fdi.modules.jobs.dependencies",
    "FactProjectionDispatcher": "fdi.modules.jobs.dispatch",
    "StageDispatcher": "fdi.modules.jobs.dispatch",
    "LeaseKeeper": "fdi.modules.jobs.leases",
    "LeaseThread": "fdi.modules.jobs.leases",
    "renewal_interval": "fdi.modules.jobs.leases",
    "EXPOSED_HEADERS": "fdi.modules.jobs.limits",
    "RateLimits": "fdi.modules.jobs.limits",
    "UPLOADS": "fdi.modules.jobs.limits",
    "admit_upload": "fdi.modules.jobs.limits",
    "refund": "fdi.modules.jobs.limits",
    "set_quota_headers": "fdi.modules.jobs.limits",
    "OutboxDispatcher": "fdi.modules.jobs.outbox",
    "OutboxPublisher": "fdi.modules.jobs.outbox",
    "STALE_SWEEPERS": "fdi.modules.jobs.outbox",
    "StaleSweeperRegistry": "fdi.modules.jobs.outbox",
    "TOPIC_AGENT_RUN": "fdi.modules.jobs.outbox",
    "TOPIC_API_JOB": "fdi.modules.jobs.outbox",
    "agent_run_message": "fdi.modules.jobs.outbox",
    "api_job_message": "fdi.modules.jobs.outbox",
    "publish_pending": "fdi.modules.jobs.outbox",
    "register_stale_sweeper": "fdi.modules.jobs.outbox",
    "sweep_stale": "fdi.modules.jobs.outbox",
    "sweep_stale_jobs": "fdi.modules.jobs.outbox",
    "JobRepository": "fdi.modules.jobs.repository",
    "LeaseLost": "fdi.modules.jobs.repository",
    "OutboxRepository": "fdi.modules.jobs.repository",
    "stale_heartbeat": "fdi.modules.jobs.repository",
    "JobAccepted": "fdi.modules.jobs.schemas",
    "JobView": "fdi.modules.jobs.schemas",
    "api_job_view": "fdi.modules.jobs.schemas",
    "JOB_HANDLERS": "fdi.modules.jobs.service",
    "JobHandlerRegistry": "fdi.modules.jobs.service",
    "JobRef": "fdi.modules.jobs.service",
    "JobRejected": "fdi.modules.jobs.service",
    "JobRuntime": "fdi.modules.jobs.service",
    "execute_job": "fdi.modules.jobs.service",
    "submit_job": "fdi.modules.jobs.submission",
}


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The public names even before first use (`dir()` would otherwise miss them)."""
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "EXPOSED_HEADERS",
    "JOB_HANDLERS",
    "STALE_SWEEPERS",
    "TOPIC_AGENT_RUN",
    "TOPIC_API_JOB",
    "UPLOADS",
    "DispatcherDep",
    "FactProjectionDispatcher",
    "FactsDispatcherDep",
    "JobAccepted",
    "JobDispatcherDep",
    "JobHandlerRegistry",
    "JobRef",
    "JobRejected",
    "JobRepository",
    "JobRuntime",
    "JobView",
    "LeaseKeeper",
    "LeaseLost",
    "LeaseThread",
    "OutboxDispatcher",
    "OutboxPublisher",
    "OutboxRepository",
    "RateLimits",
    "RateLimitsDep",
    "StageDispatcher",
    "StaleSweeperRegistry",
    "admit_upload",
    "agent_run_message",
    "api_job_message",
    "api_job_view",
    "execute_job",
    "publish_pending",
    "refund",
    "register_stale_sweeper",
    "renewal_interval",
    "set_quota_headers",
    "stale_heartbeat",
    "submit_job",
    "sweep_stale",
    "sweep_stale_jobs",
]
