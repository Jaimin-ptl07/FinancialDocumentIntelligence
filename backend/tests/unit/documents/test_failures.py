"""What kind of failure an error is, how long the next attempt waits, and what people are
told. The errors are the real ones of each library."""

import errno
import socket
from types import SimpleNamespace
from typing import Any

import httpx
import minio.error
import openai
import pytest
import requests.exceptions
import sqlalchemy.exc
import urllib3.exceptions
from azure.core import exceptions as azure
from onnxruntime.capi.onnxruntime_pybind11_state import RuntimeException as OnnxError
from pymilvus.exceptions import MilvusException

from fdi.core.config import Settings
from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.documents.pipeline.failures import (
    LONGEST_RETRY_AFTER,
    Failure,
    FailureKind,
    RetryRules,
    Service,
    StepFailure,
    classify,
    missing_object,
    public_message,
    retry_delay,
)
from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable

K, OCR, LLM, STORE, VECTORS = (FailureKind, Service.AZURE_OCR, Service.AZURE_OPENAI,
                               Service.OBJECT_STORE, Service.VECTOR_STORE)


def from_openai(status: int, **headers: str) -> openai.APIStatusError:
    response = httpx.Response(status, headers=headers,
                              request=httpx.Request("POST", "https://a.test"))
    kinds: dict[int, type[openai.APIStatusError]] = {
        400: openai.BadRequestError, 401: openai.AuthenticationError,
        403: openai.PermissionDeniedError, 404: openai.NotFoundError,
        409: openai.ConflictError, 429: openai.RateLimitError}
    return kinds.get(status, openai.InternalServerError)("x", response=response, body=None)


def given_up(reason: str, cause: BaseException | None = None) -> ModelCallFailed:
    failed = ModelCallFailed(reason, 4)
    failed.__cause__ = cause
    return failed


def from_azure(status: int, code: str | None = None, **headers: str) -> azure.HttpResponseError:
    exc = azure.HttpResponseError("x")
    exc.status_code = status
    exc.response = SimpleNamespace(headers=headers)  # type: ignore[assignment]
    exc.error = SimpleNamespace(code=code) if code else None  # type: ignore[assignment]
    return exc


def from_s3(code: str, status: int, *, key: str | None = "a/b.json",
            resource: str = "/bucket/a/b.json") -> minio.error.S3Error:
    response: Any = SimpleNamespace(status=status, headers={}, data=b"")
    return minio.error.S3Error(response, code, "x", resource, "r", "h",
                               bucket_name="bucket", object_name=key)


def from_postgres(state: str) -> sqlalchemy.exc.DBAPIError:
    orig = Exception("x")
    orig.sqlstate = state  # type: ignore[attr-defined]
    return sqlalchemy.exc.DBAPIError("select", {}, orig)


def raised_from(exc: BaseException, cause: BaseException) -> BaseException:
    exc.__cause__ = cause
    return exc


REFUSED_CONNECTION = urllib3.exceptions.MaxRetryError(None, "/", None)  # type: ignore[arg-type]


@pytest.mark.parametrize(("exc", "kind", "service"), [
    (given_up("rate_limited"), K.RATE_LIMITED, LLM),
    (given_up("retry_after_too_long"), K.RATE_LIMITED, LLM),
    (given_up("timeout"), K.UNAVAILABLE, LLM),
    (given_up("connection"), K.UNAVAILABLE, LLM),
    (given_up("server_error"), K.UNAVAILABLE, LLM),
    (given_up("retry_budget_exhausted"), K.UNAVAILABLE, LLM),
    (from_openai(400), K.REFUSED, LLM),
    (from_openai(401), K.REFUSED, LLM),
    (from_openai(403), K.REFUSED, LLM),
    (from_openai(404), K.REFUSED, LLM),
    (from_openai(409), K.UNAVAILABLE, LLM),
    (from_openai(429), K.RATE_LIMITED, LLM),
    (from_openai(503), K.UNAVAILABLE, LLM),
    (from_azure(400), K.REFUSED, OCR),
    (from_azure(401), K.REFUSED, OCR),
    (from_azure(408), K.UNAVAILABLE, OCR),
    (from_azure(429), K.RATE_LIMITED, OCR),
    (from_azure(503), K.UNAVAILABLE, OCR),
    (from_azure(200, "InvalidContent"), K.REFUSED, OCR),
    (azure.ServiceRequestError("x"), K.UNAVAILABLE, OCR),
    (azure.ServiceResponseError("x"), K.UNAVAILABLE, OCR),
    (azure.ServiceResponseTimeoutError("x"), K.UNAVAILABLE, OCR),
    (azure.IncompleteReadError("x"), K.UNAVAILABLE, OCR),
    (from_s3("NoSuchKey", 404), K.MISSING_INPUT, STORE),
    (from_s3("AccessDenied", 403), K.REFUSED, STORE),
    (from_s3("SlowDown", 503), K.UNAVAILABLE, STORE),
    (from_s3("InternalError", 500), K.UNAVAILABLE, STORE),
    (minio.error.ServerError("x", 502), K.UNAVAILABLE, STORE),
    (minio.error.InvalidResponseError(502, "text/html", "x"), K.UNAVAILABLE, STORE),
    (REFUSED_CONNECTION, K.UNAVAILABLE, STORE),
    (MilvusException(message="x"), K.UNAVAILABLE, None),  # it answered: not an outage
    (VectorStoreUnreachable("x"), K.UNAVAILABLE, VECTORS),
    (MemoryError(), K.RESOURCE, None),
    (OnnxError("Failed to allocate memory for requested buffer"), K.RESOURCE, None),
    (OnnxError("Invalid rank for input"), K.CODE_ERROR, None),
    (from_postgres("40P01"), K.UNAVAILABLE, None),
    (from_postgres("40001"), K.UNAVAILABLE, None),
    (from_postgres("55P03"), K.UNAVAILABLE, None),
    (from_postgres("23505"), K.UNAVAILABLE, None),
    (from_postgres("08006"), K.UNAVAILABLE, None),
    (from_postgres("53200"), K.UNAVAILABLE, None),
    (from_postgres("23503"), K.CODE_ERROR, None),
    (from_postgres("42703"), K.CODE_ERROR, None),
    (ConnectionRefusedError(), K.UNAVAILABLE, None),
    (TimeoutError(), K.UNAVAILABLE, None),
    (socket.gaierror(socket.EAI_NONAME, "Name or service not known"), K.UNAVAILABLE, None),
    (OSError("Multiple exceptions: [Errno 111] Connect call failed ('::1', 5432, 0, 0), "
             "[Errno 111] Connect call failed ('127.0.0.1', 5432)"), K.UNAVAILABLE, None),
    (OSError(errno.EHOSTUNREACH, "No route to host"), K.UNAVAILABLE, None),
    (httpx.ConnectError("x"), K.UNAVAILABLE, None),
    (requests.exceptions.ReadTimeout(), K.UNAVAILABLE, None),
    (ValueError("Could not load model BAAI/bge-small-en-v1.5 from any source."),
     K.UNAVAILABLE, None),
    (StepFailure(K.REFUSED, "x", service=OCR), K.REFUSED, OCR),
    (KeyError("x"), K.CODE_ERROR, None),
    (ValueError("x"), K.CODE_ERROR, None),
    (FileNotFoundError(errno.ENOENT, "No such file"), K.CODE_ERROR, None),
    (OSError("x"), K.CODE_ERROR, None),
])
def test_each_error_has_its_kind_and_service(
    exc: BaseException, kind: FailureKind, service: Service | None
) -> None:
    failure = classify(exc, "ocr")
    assert (failure.kind, failure.service) == (kind, service)


@pytest.mark.parametrize(("exc", "no_access"), [
    (from_openai(401), True), (from_openai(403), True), (from_azure(401), True),
    (from_azure(403), True), (from_azure(400), False), (from_openai(404), False),
    (StepFailure(K.REFUSED, "x", service=OCR), False)])
def test_a_wrong_key_is_told_apart(exc: BaseException, no_access: bool) -> None:
    assert classify(raised_from(RuntimeError("x"), exc), "ocr").no_access is no_access


def test_an_error_raised_from_a_known_one_has_its_kind_and_its_own_text() -> None:
    cause = given_up("connection")
    failure = classify(raised_from(RuntimeError("3 of 40 failed"), cause), "semantic")
    assert failure == Failure(K.UNAVAILABLE, LLM, None, "RuntimeError('3 of 40 failed')")


def test_the_outermost_known_error_decides() -> None:
    exc = raised_from(StepFailure(K.REFUSED, "no"), ConnectionError())
    assert classify(exc, "ocr").kind is K.REFUSED


def test_a_bug_while_an_outage_was_handled_is_still_a_bug() -> None:
    try:
        try:
            raise ConnectionError
        except ConnectionError:
            raise KeyError("x")  # noqa: B904
    except KeyError as exc:
        assert classify(exc, "ocr").kind is K.CODE_ERROR


def test_errors_that_name_each_other_as_cause_end() -> None:
    a, b = KeyError("a"), KeyError("b")
    a.__cause__, b.__cause__ = b, a
    assert classify(a, "ocr").kind is K.CODE_ERROR


@pytest.mark.parametrize("exc", [
    from_openai(429, **{"retry-after": "77"}),
    given_up("retry_after_too_long", from_openai(429, **{"retry-after": "77"})),
    from_azure(429, **{"retry-after": "77"}),
    StepFailure(K.RATE_LIMITED, "x", retry_after=77.0),
])
def test_the_wait_a_service_asks_for_is_kept(exc: BaseException) -> None:
    assert classify(exc, "ocr").retry_after == 77


@pytest.mark.parametrize(("exc", "key"), [
    (from_s3("NoSuchKey", 404), "a/b.json"),
    (from_s3("NoSuchKey", 404, key=None), "a/b.json"),
    (raised_from(RuntimeError("x"), from_s3("NoSuchKey", 404)), "a/b.json"),
    (from_s3("AccessDenied", 403), None),
    (KeyError("x"), None),
])
def test_the_missing_object_is_named(exc: BaseException, key: str | None) -> None:
    assert missing_object(exc) == key


# --- waits ------------------------------------------------------------------------


def waits(kind: FailureKind, *, rand: float = 1.0, rules: RetryRules | None = None,
          retry_after: float | None = None) -> list[float]:
    """The wait after each failure, until the step stops."""
    found: list[float] = []
    failure = Failure(kind, None, retry_after, "")
    while True:
        wait = retry_delay(failure, len(found) + 1, rand=lambda: rand,
                           rules=rules or RetryRules())
        if wait is None:
            return found
        found.append(wait)


@pytest.mark.parametrize(("kind", "attempts"), [
    (K.RATE_LIMITED, 5), (K.UNAVAILABLE, 5), (K.WORKER_LOST, 3), (K.TIMED_OUT, 2),
    (K.RESOURCE, 3), (K.UNCERTAIN_CHARGE, 2), (K.CODE_ERROR, 2), (K.REFUSED, 1),
    (K.MISSING_INPUT, 1), (K.INTERRUPTED, 1), (K.OUTDATED_INPUT, 1),
])
def test_each_kind_has_its_number_of_attempts(kind: FailureKind, attempts: int) -> None:
    assert len(waits(kind)) == attempts - 1


def test_waits_grow_to_a_quarter_of_an_hour_and_are_spread() -> None:
    assert waits(K.UNAVAILABLE) == [30, 120, 480, 900]
    assert waits(K.UNAVAILABLE, rand=0.0) == [15, 60, 240, 450]


def test_a_service_is_never_asked_sooner_than_it_said() -> None:
    assert waits(K.RATE_LIMITED, retry_after=200) == [200, 200, 480, 900]
    assert waits(K.RATE_LIMITED, retry_after=float("inf")) == [LONGEST_RETRY_AFTER] * 4


def test_the_settings_hold_the_same_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {name: f.default for name, f in Settings.model_fields.items()
              if name.startswith(("step_", "circuit_breaker"))}
    assert RetryRules.from_settings(SimpleNamespace(**values)) == RetryRules()  # type: ignore[arg-type]
    values["step_attempts_timed_out"] = 4
    rules = RetryRules.from_settings(SimpleNamespace(**values))  # type: ignore[arg-type]
    assert len(waits(K.TIMED_OUT, rules=rules)) == 3


# --- what people are told -----------------------------------------------------------


@pytest.mark.parametrize("stage", ["ocr", "semantic", "a_later_stage"])
@pytest.mark.parametrize("kind", list(FailureKind))
def test_every_kind_has_a_sentence_for_every_stage(kind: FailureKind, stage: str) -> None:
    message = public_message(kind, stage, 2)
    assert message.endswith(".") and "_" not in message


def test_the_sentence_says_what_stopped_why_and_after_how_many_attempts() -> None:
    assert public_message(K.RATE_LIMITED, "semantic", 5) == (
        "Stopped while reading the sections, after 5 attempts. Azure was too busy.")
    assert "after 1 attempt." in public_message(K.MISSING_INPUT, "chunks", 1)
