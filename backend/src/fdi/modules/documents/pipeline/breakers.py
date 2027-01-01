"""Which failures count against a service, and which steps wait while it is away (E2 spec
§5.3). Pure: `domain/health.py` has the rules of a breaker, `repositories/health.py` keeps
its state, `services/outages.py` applies it to steps."""

from fdi.modules.documents.domain.health import Away, Service, needed_services
from fdi.modules.documents.pipeline.failures import Failure, FailureKind


def says_away(failure: Failure, stage: str) -> bool:
    """Whether this failure counts against its service. A request that was answered and
    refused does not: one Report that a service always turns down must not hold up the
    others. An uncertain charge names Azure only if that was away. Nor does a service count
    that `stage` is not known to need: nothing would hold the step back, so it would be
    tried again and again without using an attempt."""
    return (failure.kind in (FailureKind.RATE_LIMITED, FailureKind.UNAVAILABLE,
                             FailureKind.UNCERTAIN_CHARGE)
            and failure.service in needed_services(stage))


def is_held_back(stage: str, step_id: str, away: Away) -> bool:
    """Whether the step has to wait: a service it needs is away, and it is not the step
    that tries it."""
    return any(away[service].test_step_id != step_id
               for service in needed_services(stage) if service in away)


def services_to_try(stage: str, away: Away) -> frozenset[Service] | None:
    """The services the step would have to try, if it were sent now. None if it cannot be:
    one of them is not to be tried yet."""
    needed = frozenset(s for s in needed_services(stage) if s in away)
    return needed if all(away[s].test_due for s in needed) else None
