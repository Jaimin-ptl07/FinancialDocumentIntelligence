"""AzureOcrClient -- OcrClient backed by Azure Document Intelligence.

Lives in `fdi.infrastructure` (does I/O): the `OcrClient` protocol and
`FakeOcrClient` live in `fdi.modules.documents.ports.ocr`, `OcrStage` in
`fdi.modules.documents.stages.ocr`. This module structurally satisfies that
protocol without importing it -- `fdi.infrastructure` sits below the modules
and may not import them (import-linter rule 1).

Reading a PDF is two calls. `submit` sends it, which is what costs money, and returns a
token for the operation Azure started. `collect` waits for its result, and can be called
again with the same token, by another process too. So the token is worth keeping, and the
PDF is never sent twice by this module.

The token holds the address of the result. It is kept out of logs and errors here.
"""

import logging
import time
from collections.abc import Mapping
from typing import Any, Final

import urllib3.exceptions
from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import (
    AzureError,
    DecodeError,
    HttpResponseError,
    ServiceRequestError,
    ServiceRequestTimeoutError,
    ServiceResponseError,
)
from azure.core.polling.base_polling import BadStatus, LROBasePolling, OperationFailed

from fdi.core.config import Settings
from fdi.infrastructure.ocr.errors import OcrResultLost, OcrUncertain, OcrUnreadable

# How long Azure may take to take the PDF, and then to answer.
SUBMIT_TIMEOUT_S: Final = 300.0
# Between two questions for a result, unless Azure names another time.
POLL_SECONDS: Final = 1.0
# While waiting for a result: failures in a row before the caller is told, and the longest
# wait between them. A longer one is left to the caller, whose worker is then free.
QUICK_RETRIES: Final = 3
LONGEST_QUICK_WAIT_S: Final = 60.0
# How long one question for a result may stay without a byte of an answer.
LONGEST_QUESTION_S: Final = 60.0

_ACCEPTED: Final = 202
_NOT_READY: Final = "the result was not ready in time"

# The SDK logs the address of every request at INFO, and that of a result is secret.
_QUIET: Final = logging.getLogger("fdi.ocr.requests")
_QUIET.setLevel(logging.WARNING)


class AzureOcrClient:
    """OcrClient backed by Azure Document Intelligence (does I/O)."""

    def __init__(
        self,
        *,
        endpoint: str,
        key: str,
        model: str,
        api_version: str,
        polling_timeout_s: int,
    ) -> None:
        self._endpoint = endpoint
        self._key = key
        self._model = model
        self._api_version = api_version
        self._polling_timeout_s = polling_timeout_s

    def submit(self, pdf: bytes) -> str:
        """Send the PDF, once, and return the token of the operation that reads it.

        `OcrUncertain` if Azure may have accepted it. Any other error means that it did
        not: its status says so (`_not_accepted`), or no connection was made."""
        answers: list[SdkAnswer] = []
        error: Exception | None = None
        with self._client() as client:
            try:
                # The generated overloads leave out raw `bytes`, which the implementation
                # takes (`isinstance(body, (IOBase, bytes))` in _operations.py).
                client.begin_analyze_document(  # type: ignore[call-overload]
                    self._model, body=pdf, polling=_NotYet(POLL_SECONDS),
                    # By default the SDK sends it again after a 500, 503 or 504, and
                    # wherever a redirect points.
                    retry_total=0, permit_redirects=False,
                    connection_timeout=SUBMIT_TIMEOUT_S, read_timeout=SUBMIT_TIMEOUT_S,
                    raw_response_hook=answers.append)
            except Exception as exc:
                error = exc
        if not answers:
            if error is not None and _never_connected(error):
                raise error
            raise OcrUncertain(
                f"the PDF was sent to Azure, and no reply came ({type(error).__name__})",
                azure_away=isinstance(error, AzureError)) from error
        # The status decides, and not the error: the SDK fails in other ways on a page of
        # a gateway, or when the body breaks off.
        answer = answers[-1].http_response
        if _not_accepted(answer.status_code):
            if isinstance(error, HttpResponseError) and error.status_code is not None:
                raise error
            raise HttpResponseError(response=answer) from error
        if answer.status_code == _ACCEPTED and answer.headers.get("Operation-Location"):
            try:
                return _token(answers[-1])
            except Exception as exc:
                # Any other error would say that the PDF was not accepted.
                raise OcrUncertain("Azure accepted the PDF, and the token of its operation "
                                   f"cannot be made ({type(exc).__name__})") from exc
        raise OcrUncertain(
            f"the PDF was sent to Azure, which answered {answer.status_code} and named no "
            f"operation", azure_away=answer.status_code >= 500) from error

    def collect(self, token: str, *, timeout_s: float) -> Mapping[str, object]:
        """The result of an operation. `TimeoutError` if Azure still reads after `timeout_s`;
        `OcrResultLost` or `OcrUnreadable` if it never will be. After any other error it may
        still be collected."""
        with self._client() as client:
            try:
                poller = client.begin_analyze_document(
                    self._model, body={}, continuation_token=token,
                    polling=_Collecting(timeout_s, endpoint=self._endpoint))
            except (ValueError, KeyError, TypeError):  # written by another version of the SDK
                raise OcrResultLost("the saved token cannot be read") from None
            try:
                return dict(poller.result().as_dict())
            except AzureError as exc:
                error = _why_not_collected(exc)
        raise error

    def analyze(self, pdf: bytes) -> Mapping[str, object]:
        return self.collect(self.submit(pdf), timeout_s=self._polling_timeout_s)

    def _client(self) -> DocumentIntelligenceClient:
        return DocumentIntelligenceClient(
            self._endpoint, AzureKeyCredential(self._key), api_version=self._api_version)

    @staticmethod
    def from_settings(settings: "Settings") -> "AzureOcrClient | None":
        if not settings.azure_di_endpoint or not settings.azure_di_key:
            return None
        return AzureOcrClient(
            endpoint=settings.azure_di_endpoint,
            key=settings.azure_di_key,
            model=settings.azure_di_model,
            api_version=settings.azure_di_api_version,
            polling_timeout_s=settings.azure_di_polling_timeout_s,
        )


type SdkAnswer = Any  # azure.core.pipeline.PipelineResponse, whose SDK hook is untyped


def _not_accepted(status: int) -> bool:
    """Whether this answer proves that Azure did not take the PDF. A 500 does not, and with
    502 or 504 a gateway had passed it on."""
    return 300 <= status < 500 or status == 503


def _never_connected(exc: BaseException) -> bool:
    """Whether not a byte of the PDF can have been sent. The SDK's own word for that,
    `ServiceRequestError`, also covers a TLS connection that broke halfway."""
    if isinstance(exc, ServiceRequestTimeoutError):
        return True
    if not isinstance(exc, ServiceRequestError):
        return False
    return any(isinstance(e, _NO_CONNECTION) or "CERTIFICATE_VERIFY_FAILED" in str(e)
               for e in (exc.inner_exception, *getattr(exc.inner_exception, "args", ())))


_NO_CONNECTION: Final = (
    urllib3.exceptions.NewConnectionError,  # refused, no route, or no such name
    urllib3.exceptions.ConnectTimeoutError)


class _NotYet(LROBasePolling):  # type: ignore[type-arg]
    """Only holds the operation that was started: `submit` does not wait for it."""

    def run(self) -> None: ...


def _token(accepted: SdkAnswer) -> str:
    """Not asked of the poller: there is none if the body broke off, and it is not needed."""
    operation = _NotYet(POLL_SECONDS)
    # It asks nothing, so it needs no client.
    operation.initialize(None, accepted, lambda _: None)  # type: ignore[arg-type]
    return operation.get_continuation_token()


class _Collecting(LROBasePolling):  # type: ignore[type-arg]
    """Asks for a result until a deadline. One failed question is not the end, as the
    result is paid for; the SDK's own retries would wait for as long as Azure asks."""

    def __init__(self, timeout_s: float, *, endpoint: str) -> None:
        super().__init__(POLL_SECONDS, path_format_arguments={"endpoint": endpoint},
                         retry_total=0, logger=_QUIET)
        self._ends_at = time.monotonic() + timeout_s
        self._has_answered = False

    def update_status(self) -> None:
        failures = 0
        while True:
            # At least a second, or the last question could not be answered. And not all
            # the time there is, or an Azure that hangs would look like one slow answer.
            left = min(max(self._left(), 1.0), LONGEST_QUESTION_S)
            self._operation_config |= {"connection_timeout": left, "read_timeout": left}
            try:
                super().update_status()
                self._has_answered = True
                return
            except (ServiceRequestError, ServiceResponseError, DecodeError, BadStatus) as exc:
                asked = 0.0
                if isinstance(exc, BadStatus):
                    status = self._pipeline_response.http_response.status_code
                    asked = self._extract_delay()
                    if not (status in (408, 429) or status >= 500) or (
                            asked > LONGEST_QUICK_WAIT_S):
                        raise
                wait = max(asked, POLL_SECONDS * 2**failures)
                # Without time for another question this is what went wrong, unless it was
                # the only one that failed: then Azure is slow.
                if wait >= self._left() and self._has_answered and failures == 0:
                    raise TimeoutError(_NOT_READY) from None
                if failures >= QUICK_RETRIES or wait >= self._left():
                    raise
            failures += 1
            self._sleep(wait)

    def _sleep(self, delay: float) -> None:
        if delay >= self._left():
            raise TimeoutError(_NOT_READY)
        super()._sleep(delay)

    def _left(self) -> float:
        return self._ends_at - time.monotonic()


def _why_not_collected(exc: AzureError) -> Exception:
    """What to raise for it: without the token, which the SDK attaches, and without the
    frames and causes that hold the address of the result or a part of it."""
    status = getattr(exc, "status_code", None)
    if isinstance(exc.__cause__, OperationFailed):
        error = getattr(exc, "error", None)
        code = str(getattr(error, "code", None) or "")
        text = f"Azure accepted the PDF and could not read it ({code or 'no reason given'})"
        its_own_fault = not code or any(
            word in code.lower() for word in ("internal", "unavailable", "timeout"))
        return OcrResultLost(text) if its_own_fault else OcrUnreadable(text)
    if status in (404, 410):
        return OcrResultLost(f"Azure does not have the result any more ({status})")
    if isinstance(exc, HttpResponseError) and (status is None or status < 400):
        return ServiceResponseError("Azure's reply about the result was not understood")
    exc.continuation_token = None
    exc.__cause__ = exc.__context__ = None
    return exc.with_traceback(None)
