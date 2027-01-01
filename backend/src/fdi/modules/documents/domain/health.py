"""The outside services a step needs, and when one of them counts as away (E2 spec §5.3).
Pure: `repositories/health.py` keeps the state."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

# No service is waited for longer than an outage may last (spec §5.3), whatever it asks.
LONGEST_RETRY_AFTER: Final = 24 * 3600.0


class Service(StrEnum):
    AZURE_OCR = "azure_ocr"
    AZURE_OPENAI = "azure_openai"
    OBJECT_STORE = "object_store"
    VECTOR_STORE = "vector_store"


# What a step needs besides the object store, which every step reads and writes.
STEP_SERVICE: Final[Mapping[str, Service]] = {
    "ocr": Service.AZURE_OCR,
    "semantic": Service.AZURE_OPENAI,
    "fog_mapping": Service.AZURE_OPENAI,
    "index": Service.VECTOR_STORE,
}

# The steps that Azure charges for.
PAID_STAGES: Final = frozenset(
    stage for stage, service in STEP_SERVICE.items()
    if service in (Service.AZURE_OCR, Service.AZURE_OPENAI))


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    TESTING = "testing"


@dataclass(frozen=True)
class HealthView:
    """A service that is away. `test_step_id`: the step that may try it now. `test_due`:
    there is none, and the time for the next has come."""

    test_step_id: str | None = None
    test_due: bool = False


Away = Mapping[Service, HealthView]


@dataclass(frozen=True)
class Opening:
    """In seconds: `cooldown` is what the next one is doubled from, `test_in` the time
    until the next test, which is longer when the service asked for that."""

    cooldown: float
    test_in: float


def needed_services(stage: str) -> tuple[Service, ...]:
    """In the order their rows are locked in."""
    own = STEP_SERVICE.get(stage)
    return tuple(sorted({Service.OBJECT_STORE, own} if own else {Service.OBJECT_STORE}))


@dataclass(frozen=True)
class BreakerRules:
    """When a service counts as away, and how it is tried again (spec §5.3). All in
    seconds but `failures`."""

    enabled: bool = True
    failures: int = 3  # in a row, over every worker
    long_wait: float = 60.0  # a service that asks for more than this is away at once
    first_cooldown: float = 30.0
    longest_cooldown: float = 600.0
    longest_outage: float = 24 * 3600.0
    # A test whose message no worker has taken for so long is over.
    test_lost_after: float = 300.0


def after_failure(
    rules: BreakerRules, *, failures: int, tested_after: float | None, asked: float | None
) -> Opening | None:
    """Whether the breaker opens, or opens again, at a failure. `failures`: how many in a
    row, with this one. `tested_after`: the cooldown before the test that failed now, or
    None if this was no test. `asked`: how long the service wants to be left alone."""
    asked = min(asked or 0.0, LONGEST_RETRY_AFTER)
    if tested_after is not None:
        cooldown = min(rules.longest_cooldown, 2 * tested_after)
    elif failures >= rules.failures or asked > rules.long_wait:
        cooldown = rules.first_cooldown
    else:
        return None
    return Opening(cooldown, max(cooldown, asked))
