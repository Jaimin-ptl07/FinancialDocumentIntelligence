"""Why a step failed, and what follows from it (E2 spec §5.1). Pure: an exception goes in,
a kind, a wait and a sentence come out. What is queued is decided in `services/retries.py`.

The errors of the service clients are told apart by the library they come from, without
importing it: some are a higher module's, and a worker need not have loaded them all."""

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, Self

from fdi.core.config import Settings
from fdi.infrastructure.db.errors import may_pass, unreachable
from fdi.infrastructure.llm import model_policy
from fdi.infrastructure.llm.model_policy import ModelCallFailed, retry_after_seconds
from fdi.modules.documents.domain.health import LONGEST_RETRY_AFTER as LONGEST_RETRY_AFTER
from fdi.modules.documents.domain.health import BreakerRules as BreakerRules
from fdi.modules.documents.domain.health import Service as Service


class FailureKind(StrEnum):
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    WORKER_LOST = "worker_lost"
    TIMED_OUT = "timed_out"
    RESOURCE = "resource"
    # A stored result has gone, or was never made.
    MISSING_INPUT = "missing_input"
    REFUSED = "refused"
    # Azure was sent a PDF and no result will come: it may have charged for it.
    UNCERTAIN_CHARGE = "uncertain_charge"
    CODE_ERROR = "code_error"
    # Ended by an admin or a deploy.
    INTERRUPTED = "interrupted"
    # A result it needs must first be made again. Not the step's fault: it did not start,
    # and runs once that is done.
    OUTDATED_INPUT = "outdated_input"


class StepFailure(Exception):
    """For a stage that knows itself what kind of failure this is."""

    def __init__(self, kind: FailureKind, message: str, *, service: Service | None = None,
                 retry_after: float | None = None) -> None:
        super().__init__(message)
        self.kind, self.service, self.retry_after = kind, service, retry_after


@dataclass(frozen=True)
class Failure:
    """`no_access`: Azure refused our key, not the request. `detail` is the technical text,
    for admins only. `service` is the one
    that was away or refused. It is None when a service was there and failed this one
    request, which says nothing about the next: only an outage counts for a breaker."""

    kind: FailureKind
    service: Service | None
    retry_after: float | None
    detail: str
    no_access: bool = False


# --- how often, and after how long ------------------------------------------------

BACKOFF_FACTOR: Final = 4


@dataclass(frozen=True)
class RetryRules:
    """`attempts`: how often a step may fail in each way before it stops; a kind that is
    not named is not tried again. `total` bounds a step that fails now in one way, now in
    another. What fails because a service is away is not counted: see `breakers`."""

    attempts: Mapping[FailureKind, int] = field(default_factory=lambda: {
        FailureKind.RATE_LIMITED: 5,
        FailureKind.UNAVAILABLE: 5,
        FailureKind.WORKER_LOST: 3,
        FailureKind.TIMED_OUT: 2,
        FailureKind.RESOURCE: 3,
        FailureKind.UNCERTAIN_CHARGE: 2,
        FailureKind.CODE_ERROR: 2,
    })
    total: int = 8
    first_wait: float = 30.0
    longest_wait: float = 900.0
    breakers: BreakerRules = field(default_factory=BreakerRules)

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            attempts={
                FailureKind.RATE_LIMITED: settings.step_attempts_rate_limited,
                FailureKind.UNAVAILABLE: settings.step_attempts_unavailable,
                FailureKind.WORKER_LOST: settings.step_attempts_worker_lost,
                FailureKind.TIMED_OUT: settings.step_attempts_timed_out,
                FailureKind.RESOURCE: settings.step_attempts_resource,
                FailureKind.UNCERTAIN_CHARGE: settings.step_attempts_uncertain_charge,
                FailureKind.CODE_ERROR: settings.step_attempts_code_error,
            },
            total=settings.step_attempts_total,
            first_wait=settings.step_retry_first_wait_seconds,
            longest_wait=settings.step_retry_longest_wait_seconds,
            breakers=BreakerRules(
                enabled=settings.circuit_breakers_enabled,
                failures=settings.circuit_breaker_failures,
                long_wait=settings.circuit_breaker_long_wait_seconds,
                first_cooldown=settings.circuit_breaker_first_cooldown_seconds,
                longest_cooldown=settings.circuit_breaker_longest_cooldown_seconds,
                longest_outage=settings.circuit_breaker_longest_outage_seconds,
                test_lost_after=settings.step_resend_after_seconds,
            ),
        )


DEFAULT_RULES: Final = RetryRules()


def retry_delay(
    f: Failure, attempt: int, *, rand: Callable[[], float], rules: RetryRules = DEFAULT_RULES
) -> float | None:
    """The seconds to wait after the `attempt`-th failure of this kind, or None to stop.

    Between half of 30 s, 2 min, 8 min, 15 min and all of it: steps that failed together
    do not come back together, and none comes back at once."""
    if attempt >= rules.attempts.get(f.kind, 1):
        return None
    ceiling: float = min(
        rules.longest_wait, rules.first_wait * BACKOFF_FACTOR ** (attempt - 1))
    wait = ceiling * (1 + rand()) / 2
    return max(wait, min(f.retry_after or 0.0, LONGEST_RETRY_AFTER))


# --- what kind of failure it is ---------------------------------------------------


@dataclass(frozen=True)
class _Cause:
    kind: FailureKind
    service: Service | None = None
    retry_after: float | None = None
    no_access: bool = False


def classify(exc: BaseException, stage: str) -> Failure:
    """The kind of the outermost error that is known, looking through those that were
    raised `from` another. Anything else is a fault in the code."""
    known = (cause for e in _chain(exc) if (cause := _recognise(e)) is not None)
    cause = next(known, _Cause(FailureKind.CODE_ERROR))
    detail = str(exc) if isinstance(exc, StepFailure) else repr(exc)
    return Failure(cause.kind, cause.service, cause.retry_after, detail, cause.no_access)


def missing_object(exc: BaseException) -> str | None:
    """The key of the stored object that `exc` says is not there."""
    for e in _chain(exc):
        if _comes_from(e, "minio") and getattr(e, "code", None) in _NOT_THERE:
            # The resource is /<bucket>/<key>.
            resource = str(getattr(e, "resource", None) or "").split("/", 2)
            named = getattr(e, "object_name", None) or (resource[2] if resource[2:] else None)
            return str(named) if named else None
    return None


def _chain(exc: BaseException) -> Iterator[BaseException]:
    # Not `__context__`: what was being handled when a bug struck does not explain it.
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__


def _comes_from(exc: BaseException, library: str) -> bool:
    return any(c.__module__.partition(".")[0] == library for c in type(exc).__mro__)


def _is_a(exc: BaseException, *names: str) -> bool:
    return any(c.__name__ in names for c in type(exc).__mro__)


def _recognise(exc: BaseException) -> _Cause | None:
    if isinstance(exc, StepFailure):
        return _Cause(exc.kind, exc.service, exc.retry_after)
    if isinstance(exc, MemoryError) or (
            _comes_from(exc, "onnxruntime") and "alloc" in str(exc).lower()):
        return _Cause(FailureKind.RESOURCE)
    if isinstance(exc, ModelCallFailed):
        return _given_up(exc)
    if _comes_from(exc, "openai"):
        return _openai(exc)
    if _comes_from(exc, "azure"):
        return _azure_ocr(exc)
    if _comes_from(exc, "minio"):
        return _object_store(exc)
    if _comes_from(exc, "urllib3"):  # which only the store's client lets through
        return _Cause(FailureKind.UNAVAILABLE, Service.OBJECT_STORE)
    if _is_a(exc, "VectorStoreUnreachable"):
        return _Cause(FailureKind.UNAVAILABLE, Service.VECTOR_STORE)
    if _comes_from(exc, "pymilvus"):
        # Milvus answered, or it would be the one above: too busy, say, or still starting.
        # So it may pass, but it is no outage of the service.
        return _Cause(FailureKind.UNAVAILABLE)
    if may_pass(exc) or unreachable(exc) or (
            _comes_from(exc, "httpx") and _is_a(exc, "TransportError")) or (
            # The embedding model could not be fetched, which happens once per machine.
            _comes_from(exc, "requests") and _is_a(exc, "ConnectionError", "Timeout")) or (
            isinstance(exc, ValueError) and str(exc).startswith("Could not load model")):
        return _Cause(FailureKind.UNAVAILABLE)
    return None


def _given_up(exc: ModelCallFailed) -> _Cause:
    limited = exc.reason in (model_policy.RATE_LIMITED, "retry_after_too_long")
    asked = retry_after_seconds(exc.__cause__) if exc.__cause__ is not None else None
    return _Cause(FailureKind.RATE_LIMITED if limited else FailureKind.UNAVAILABLE,
                  Service.AZURE_OPENAI, asked)


def _openai(exc: BaseException) -> _Cause | None:
    """One the policy did not try again, or that came past it."""
    transient = model_policy.classify(exc)
    if transient is not None:
        return _Cause(FailureKind.RATE_LIMITED if transient == model_policy.RATE_LIMITED
                      else FailureKind.UNAVAILABLE,
                      Service.AZURE_OPENAI, retry_after_seconds(exc))
    if getattr(exc, "status_code", None) is None:
        return None
    return _Cause(FailureKind.REFUSED, Service.AZURE_OPENAI, no_access=_no_access(exc))


def _azure_ocr(exc: BaseException) -> _Cause | None:
    """None of these is an uncertain charge: either the PDF was not accepted, or it was, and
    the next attempt asks for the same result. A submission whose reply was lost comes as a
    `StepFailure` (`services/ocr_operations.py`)."""
    if _is_a(exc, "ServiceRequestError", "ServiceResponseError", "DecodeError"):
        return _Cause(FailureKind.UNAVAILABLE, Service.AZURE_OCR)
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        return None
    if status == 429:
        return _Cause(FailureKind.RATE_LIMITED, Service.AZURE_OCR, retry_after_seconds(exc))
    if status == 408 or status >= 500:
        return _Cause(FailureKind.UNAVAILABLE, Service.AZURE_OCR, retry_after_seconds(exc))
    return _Cause(FailureKind.REFUSED, Service.AZURE_OCR, no_access=_no_access(exc))


def _no_access(exc: BaseException) -> bool:
    return getattr(exc, "status_code", None) in (401, 403)


_NOT_THERE: Final = ("NoSuchKey", "NoSuchObject")
_WRONG_KEY: Final = ("AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch")


def _object_store(exc: BaseException) -> _Cause:
    code = getattr(exc, "code", None)
    kind = (FailureKind.MISSING_INPUT if code in _NOT_THERE
            else FailureKind.REFUSED if code in _WRONG_KEY else FailureKind.UNAVAILABLE)
    status = getattr(getattr(exc, "response", None), "status", None)
    answered = kind is FailureKind.UNAVAILABLE and isinstance(status, int) and (
        400 <= status < 500)
    return _Cause(kind, None if answered else Service.OBJECT_STORE)


# --- what people are told ---------------------------------------------------------

# Noted on a step that stopped because Azure refused our key.
NO_ACCESS: Final = "no_access"
ACCESS_REFUSED: Final = "Azure refused access. An admin needs to check the connection"

_DOING: Final = {
    "ocr": "reading the PDF",
    "semantic": "reading the sections",
    "fog_mapping": "matching the lines to Concepts",
    "embedding": "making the Report searchable",
    "index": "making the Report searchable",
    "company_link": "filing the Report under its Company",
    "facts": "storing the figures",
}

_WHY: Final = {
    FailureKind.RATE_LIMITED: "Azure was too busy.",
    FailureKind.UNAVAILABLE: "A service it needs could not be reached.",
    FailureKind.WORKER_LOST: "The work was cut off each time.",
    FailureKind.TIMED_OUT: "It took too long.",
    FailureKind.RESOURCE: "There was not enough memory.",
    FailureKind.MISSING_INPUT: "A stored result it needs is missing.",
    FailureKind.REFUSED: "A service refused the request. An admin has to look at it.",
    FailureKind.UNCERTAIN_CHARGE: "Azure gave no result and may have charged for the PDF, so "
                                  "it is not sent again automatically.",
    FailureKind.CODE_ERROR: "Something went wrong in FDI.",
    FailureKind.INTERRUPTED: "It was ended by an admin.",
}


def public_message(
    kind: FailureKind, stage: str, attempts: int, *, no_access: bool = False
) -> str:
    """Why a step stopped, for anyone: never the technical text."""
    if no_access:
        return f"{ACCESS_REFUSED}."
    if kind is FailureKind.REFUSED and stage == "ocr":
        return ("This PDF could not be read. Upload another copy. If that fails too, "
                "tell an admin.")
    if kind is FailureKind.OUTDATED_INPUT:
        return "Waiting for an earlier step, which has to be done again first."
    tried = "1 attempt" if attempts == 1 else f"{attempts} attempts"
    return (f"Stopped while {_DOING.get(stage, 'processing the Report')}, after {tried}. "
            f"{_WHY[kind]}")
