"""Jobs' request-scoped dependencies (ruling R3.7): the dispatcher lifespan
builds, the per-Invitee limits, and the `Idempotency-Key`. The request's
correlation id (`CorrelationIdDep`) lives in `fdi.observability.correlation`."""

from typing import Annotated

from fastapi import Depends, Header, Request

from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs.idempotency import KEY_PATTERN, MAX_KEY_LENGTH, Idempotency
from fdi.modules.jobs.limits import RateLimits
from fdi.modules.jobs.outbox import OutboxDispatcher
from fdi.modules.jobs.repository import KeyOwner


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


def get_idempotency(
    request: Request, user_id: CurrentUserDep,
    idempotency_key: Annotated[str | None, Header(
        min_length=1, max_length=MAX_KEY_LENGTH, pattern=KEY_PATTERN,
        description="A new one for each action. The same one again, within 24 hours, when "
                    "that action is sent again: it is then answered as the first time, and "
                    "nothing is started twice. 409 if it was used for another request.",
    )] = None,
) -> Idempotency:
    # The endpoint's name: `route.path` lacks the prefixes of the routers around it.
    owner = None if idempotency_key is None else KeyOwner(
        user_id, request.scope["endpoint"].__name__, idempotency_key)
    return Idempotency(owner, dict(request.path_params))


IdempotencyDep = Annotated[Idempotency, Depends(get_idempotency)]
JobDispatcherDep = Annotated[OutboxDispatcher, Depends(get_job_dispatcher)]
RateLimitsDep = Annotated[RateLimits, Depends(get_rate_limits)]
