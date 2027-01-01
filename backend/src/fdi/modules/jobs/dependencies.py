"""Jobs' request-scoped dependencies (ruling R3.7): the dispatcher lifespan
builds and the per-Invitee limits. The request's
correlation id (`CorrelationIdDep`) lives in `fdi.observability.correlation`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.modules.jobs.limits import RateLimits
from fdi.modules.jobs.outbox import OutboxDispatcher


def get_job_dispatcher(request: Request) -> OutboxDispatcher:
    """The outbox publisher for API jobs and Agent runs (T5, S6), built in
    lifespan beside `dispatcher` and for the same reason: only the
    composition root may name the tasks."""
    job_dispatcher: OutboxDispatcher = request.app.state.job_dispatcher
    return job_dispatcher


def get_rate_limits(request: Request) -> RateLimits:
    """The per-Invitee limits (T7), built in lifespan."""
    limits: RateLimits = request.app.state.rate_limits
    return limits


JobDispatcherDep = Annotated[OutboxDispatcher, Depends(get_job_dispatcher)]
RateLimitsDep = Annotated[RateLimits, Depends(get_rate_limits)]
