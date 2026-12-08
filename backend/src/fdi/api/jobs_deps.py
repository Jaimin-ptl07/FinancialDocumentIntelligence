"""Jobs' request-scoped dependencies (ruling R3.7): the dispatchers lifespan
builds, the per-Invitee limits, and the request's correlation id that job
rows are stamped with. Moved out of `fdi.api.deps`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.api.limits import RateLimits
from fdi.pipeline.dispatch import FactProjectionDispatcher, StageDispatcher
from fdi.pipeline.outbox import OutboxDispatcher
from fdi.platform.obs.logging import get_correlation_id as _get_bound_correlation_id


def get_correlation_id() -> str:
    """The id `CorrelationIdMiddleware` bound for this request.

    Raises rather than returning `""`. `get_correlation_id()` returns the empty
    string when unbound, never None -- so the obvious call site writes a `str`
    that satisfies the repository's signature, satisfies mypy, and means nothing,
    and `ix_jobs_correlation_id` collects one entry shared by every context-less
    job. There are three ways to spell "absent" (NULL, "", a real id) and only
    one of them any type checker objects to.

    An empty id here is a wiring bug -- the middleware is missing -- so it fails
    loudly as a 500 with a traceback naming this function, instead of quietly
    poisoning a column that a later index scan will have to be trusted.
    """
    correlation_id = _get_bound_correlation_id()
    if not correlation_id:
        raise RuntimeError(
            "No correlation id bound for this request. CorrelationIdMiddleware "
            "must be installed on the app -- see fdi.api.app.create_app."
        )
    return correlation_id


def get_dispatcher(request: Request) -> StageDispatcher:
    """The dispatcher built in lifespan, which is the only thing that knows the task.

    `api` may not import `fdi.workers`, so the route cannot reach the task itself.
    It asks for a StageDispatcher and stays ignorant of what is inside it -- which
    is also what lets the route be tested without a broker.
    """
    dispatcher: StageDispatcher = request.app.state.dispatcher
    return dispatcher


def get_facts_dispatcher(request: Request) -> FactProjectionDispatcher | None:
    """The Financial fact re-projection publisher (S5), or None in an app
    built without one."""
    dispatcher = getattr(request.app.state, "facts_dispatcher", None)
    return dispatcher if isinstance(dispatcher, FactProjectionDispatcher) else None


def get_job_dispatcher(request: Request) -> OutboxDispatcher:
    """The outbox publisher for API jobs and Agent runs (T5, S6), built in
    lifespan beside `dispatcher` and for the same reason: only the
    composition root may name the tasks."""
    job_dispatcher: OutboxDispatcher = request.app.state.job_dispatcher
    return job_dispatcher


def get_rate_limits(request: Request) -> RateLimits:
    """The per-Invitee limits (T7), built in lifespan around one Redis client."""
    limits: RateLimits = request.app.state.rate_limits
    return limits


CorrelationIdDep = Annotated[str, Depends(get_correlation_id)]
DispatcherDep = Annotated[StageDispatcher, Depends(get_dispatcher)]
JobDispatcherDep = Annotated[OutboxDispatcher, Depends(get_job_dispatcher)]
FactsDispatcherDep = Annotated[FactProjectionDispatcher | None, Depends(get_facts_dispatcher)]
RateLimitsDep = Annotated[RateLimits, Depends(get_rate_limits)]
