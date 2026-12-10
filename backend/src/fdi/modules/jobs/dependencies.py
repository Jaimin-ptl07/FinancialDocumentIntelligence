"""Jobs' request-scoped dependencies (ruling R3.7): the dispatchers lifespan
builds and the per-Invitee limits. Moved out of `fdi.api.deps`. The request's
correlation id (`CorrelationIdDep`) lives in `fdi.observability.correlation`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.modules.jobs.dispatch import FactProjectionDispatcher, StageDispatcher
from fdi.modules.jobs.limits import RateLimits
from fdi.modules.jobs.outbox import OutboxDispatcher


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


DispatcherDep = Annotated[StageDispatcher, Depends(get_dispatcher)]
JobDispatcherDep = Annotated[OutboxDispatcher, Depends(get_job_dispatcher)]
FactsDispatcherDep = Annotated[FactProjectionDispatcher | None, Depends(get_facts_dispatcher)]
RateLimitsDep = Annotated[RateLimits, Depends(get_rate_limits)]
