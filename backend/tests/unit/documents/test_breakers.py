"""When a service counts as away, which step tries it, and what that leaves of a step's
attempts, with the breakers in memory (`conftest.Health`)."""

import errno
import socket
from types import SimpleNamespace
from typing import Any

import pytest
from pymilvus.exceptions import MilvusException

from fdi.core.config import Settings
from fdi.modules.documents.domain.health import (
    STEP_SERVICE,
    HealthView,
    Opening,
    after_failure,
    needed_services,
)
from fdi.modules.documents.pipeline.breakers import is_held_back, says_away, services_to_try
from fdi.modules.documents.pipeline.failures import (
    BreakerRules,
    Failure,
    FailureKind,
    RetryRules,
    Service,
    classify,
)
from fdi.modules.documents.pipeline.registry import REGISTRY
from fdi.modules.documents.pipeline.run import PAID_STAGES
from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable
from tests.unit.documents.test_failures import (
    REFUSED_CONNECTION,
    from_azure,
    from_openai,
    from_s3,
    given_up,
)

OCR, LLM, STORE, VECTORS = (Service.AZURE_OCR, Service.AZURE_OPENAI, Service.OBJECT_STORE,
                            Service.VECTOR_STORE)
RULES = BreakerRules()


def test_every_step_needs_the_object_store_and_some_one_service_more() -> None:
    import fdi.workers.composition  # noqa: F401 -- registers every step

    assert set(STEP_SERVICE) <= set(REGISTRY.all()) and set(STEP_SERVICE) >= PAID_STAGES
    assert needed_services("facts") == (STORE,)
    for stage, service in STEP_SERVICE.items():
        assert set(needed_services(stage)) == {service, STORE}
        assert list(needed_services(stage)) == sorted(needed_services(stage)), "one lock order"


@pytest.mark.parametrize(("exc", "stage", "counts"), [
    (given_up("server_error"), "semantic", True),
    (given_up("rate_limited"), "fog_mapping", True),
    (from_azure(503), "ocr", True),
    (from_azure(429), "ocr", True),
    (from_s3("SlowDown", 503), "chunks", True),
    (REFUSED_CONNECTION, "ocr", True),
    (VectorStoreUnreachable("x"), "index", True),
    (MilvusException(message="invalid vector"), "index", False),
    (from_s3("EntityTooLarge", 400), "chunks", False),
    (from_s3("NoSuchKey", 404), "chunks", False),
    (from_azure(200, "InternalServerError"), "ocr", False),  # it gave this PDF up
    (from_azure(400), "ocr", False),
    (from_openai(401), "semantic", False),
    (given_up("server_error"), "chunks", False),  # which nothing would hold back
    (ConnectionRefusedError(), "semantic", False),  # Postgres, or nobody knows what
    (socket.gaierror(socket.EAI_NONAME, "postgres"), "index", False),
    (OSError(errno.EHOSTUNREACH, "No route to host"), "ocr", False),
    (OSError("Multiple exceptions: [Errno 111] Connect call failed"), "chunks", False),
    (KeyError("x"), "semantic", False),
])
def test_only_a_service_that_is_away_is_counted(
    exc: BaseException, stage: str, counts: bool
) -> None:
    """One Report that a service always turns down must not hold up all the others."""
    assert says_away(classify(exc, stage), stage) is counts


@pytest.mark.parametrize("kind", [k for k in FailureKind if k not in (
    FailureKind.RATE_LIMITED, FailureKind.UNAVAILABLE, FailureKind.UNCERTAIN_CHARGE)])
def test_no_other_kind_counts(kind: FailureKind) -> None:
    assert not says_away(Failure(kind, LLM, 300.0, "x"), "semantic")


@pytest.mark.parametrize(("service", "counts"), [(Service.AZURE_OCR, True), (None, False)])
def test_an_uncertain_charge_counts_if_it_names_azure(
    service: Service | None, counts: bool
) -> None:
    failure = Failure(FailureKind.UNCERTAIN_CHARGE, service, None, "x")
    assert says_away(failure, "ocr") is counts


def test_it_opens_at_the_third_failure_or_when_asked_to_wait_for_over_a_minute() -> None:
    def closed(failures: int, asked: float | None = None) -> Opening | None:
        return after_failure(RULES, failures=failures, tested_after=None, asked=asked)

    assert [closed(n) for n in (1, 2)] == [None, None]
    assert closed(3) == Opening(30, 30)
    assert closed(1, asked=60) is None
    assert closed(1, asked=61) == Opening(30, 61)
    assert closed(3, asked=45) == Opening(30, 45)
    assert closed(1, asked=float("inf")) == Opening(30, 24 * 3600)


def test_each_test_that_fails_doubles_the_wait_up_to_ten_minutes() -> None:
    waits, cooldown = [], 30.0
    for _ in range(6):
        opening = after_failure(RULES, failures=3, tested_after=cooldown, asked=None)
        assert opening is not None
        waits.append(opening.test_in)
        cooldown = opening.cooldown
    assert waits == [60, 120, 240, 480, 600, 600]
    asked = after_failure(RULES, failures=3, tested_after=30, asked=300)
    assert asked == Opening(60, 300), "what it asks for does not lengthen the waits after it"


def test_a_step_is_held_back_by_any_service_it_needs() -> None:
    away = {LLM: HealthView(), STORE: HealthView("s1")}
    assert is_held_back("semantic", "s1", away), "it tries the store, not Azure"
    assert not is_held_back("chunks", "s1", away)
    assert is_held_back("chunks", "s2", away)
    assert not is_held_back("chunks", "s2", {LLM: HealthView(), OCR: HealthView()})


def test_a_step_tries_everything_it_needs_or_nothing() -> None:
    assert services_to_try("semantic", {}) == frozenset()
    assert services_to_try("semantic", {LLM: HealthView(test_due=True)}) == {LLM}
    both = {LLM: HealthView(test_due=True), STORE: HealthView(test_due=True)}
    assert services_to_try("semantic", both) == {LLM, STORE}
    assert services_to_try("semantic", {**both, STORE: HealthView()}) is None


def test_the_settings_hold_the_numbers_of_the_spec() -> None:
    values: dict[str, Any] = {name: f.default for name, f in Settings.model_fields.items()}
    assert RetryRules.from_settings(SimpleNamespace(**values)).breakers == RULES  # type: ignore[arg-type]
    assert (RULES.enabled, RULES.failures, RULES.long_wait) == (True, 3, 60)
    assert (RULES.first_cooldown, RULES.longest_cooldown) == (30, 600)
    assert (RULES.longest_outage, RULES.test_lost_after) == (86_400, 300)
