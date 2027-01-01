"""AzureOcrClient over the real SDK, against a local server that answers as Azure does.

What matters is the number of times a PDF is sent: each may be charged for."""

import base64
import json
import logging
import socket
from collections.abc import AsyncIterator

import pytest
import structlog
from azure.core.exceptions import HttpResponseError, ServiceRequestError, ServiceResponseError

from fdi.core.config import Settings
from fdi.infrastructure.ocr import azure as ocr
from fdi.infrastructure.ocr.errors import OcrResultLost, OcrUncertain, OcrUnreadable
from tests.conftest import TEST_SIGNING_SECRET
from tests.harness.processing.fake_azure import FakeAzure, Reply, _Answer
from tests.harness.processing.report import REPORT_PDF


@pytest.fixture
async def azure() -> AsyncIterator[FakeAzure]:
    async with FakeAzure() as fake:
        yield fake


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr, "POLL_SECONDS", 0.01)


def client(port: int) -> ocr.AzureOcrClient:
    return ocr.AzureOcrClient(endpoint=f"http://127.0.0.1:{port}", key="k",
                              model="prebuilt-layout", api_version="2024-11-30",
                              polling_timeout_s=20)


# --- submit -------------------------------------------------------------------------


def test_analyze_submits_once_and_collects(azure: FakeAzure) -> None:
    assert client(azure.port).analyze(REPORT_PDF)["pages"]
    assert (azure.ocr_submits, azure.ocr_collects) == (1, 1)


@pytest.mark.parametrize("status", [429, 500, 503, 504])
def test_a_refused_submit_is_not_sent_again(azure: FakeAzure, status: int) -> None:
    """Not even when Azure says when to come back."""
    azure.script("ocr", Reply(status=status, retry_after="0"))
    with pytest.raises(HttpResponseError) as raised:
        client(azure.port).submit(REPORT_PDF)
    assert raised.value.status_code == status
    assert (azure.faulted["ocr"], azure.ocr_submits) == (1, 0)


def test_an_error_page_is_an_answer_too(
    azure: FakeAzure, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway answers in HTML, on which the SDK fails with a JSON error."""
    monkeypatch.setattr(azure, "handle", lambda *a: _Answer("<html>", 502))
    monkeypatch.setattr(json, "dumps", lambda *a, **k: "<html>")
    with pytest.raises(HttpResponseError) as raised:
        client(azure.port).submit(REPORT_PDF)
    assert raised.value.status_code == 502


def test_a_dropped_reply_is_uncertain(azure: FakeAzure) -> None:
    azure.script("ocr", Reply(drop="after"))
    with pytest.raises(OcrUncertain):
        client(azure.port).submit(REPORT_PDF)
    assert azure.ocr_submits == 1


def test_a_read_timeout_on_submit_is_uncertain(
    azure: FakeAzure, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr, "SUBMIT_TIMEOUT_S", 0.3)
    azure.script("ocr", Reply(wait=1))
    with pytest.raises(OcrUncertain):
        client(azure.port).submit(REPORT_PDF)
    assert azure.ocr_submits == 1


def test_an_accepted_pdf_without_an_operation_is_uncertain(
    azure: FakeAzure, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(azure, "handle", lambda *a: _Answer(None, 202))
    with pytest.raises(OcrUncertain):
        client(azure.port).submit(REPORT_PDF)


def test_a_connection_that_was_never_made_is_not_uncertain() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    with pytest.raises(ServiceRequestError):
        client(free).submit(REPORT_PDF)


def test_an_unknown_host_is_not_uncertain() -> None:
    nowhere = ocr.AzureOcrClient(endpoint="http://nowhere.invalid", key="k", model="m",
                                 api_version="v", polling_timeout_s=1)
    with pytest.raises(ServiceRequestError):
        nowhere.submit(REPORT_PDF)


# --- collect ------------------------------------------------------------------------


def test_a_token_survives_a_new_client(azure: FakeAzure) -> None:
    token = client(azure.port).submit(REPORT_PDF)
    for _ in range(2):
        assert client(azure.port).collect(token, timeout_s=20)["pages"]
    assert azure.ocr_submits == 1


def test_collect_stops_in_time(azure: FakeAzure) -> None:
    azure.delay("ocr", 60)
    token = client(azure.port).submit(REPORT_PDF)
    with pytest.raises(TimeoutError):
        client(azure.port).collect(token, timeout_s=1.5)


def test_collect_survives_short_faults(azure: FakeAzure) -> None:
    token = client(azure.port).submit(REPORT_PDF)
    azure.script("ocr", Reply(status=503), Reply(drop="before"),
                 Reply(status=429, retry_after="0"))
    assert client(azure.port).collect(token, timeout_s=20)["pages"]
    assert azure.ocr_submits == 1


@pytest.mark.parametrize(("reply", "error"), [
    (Reply(status=503), HttpResponseError), (Reply(drop="before"), ServiceResponseError),
    (Reply(status=429, retry_after="3600"), HttpResponseError),
    (Reply(status=401), HttpResponseError)])
def test_collect_gives_up_without_losing_the_operation(
    azure: FakeAzure, reply: Reply, error: type[Exception]
) -> None:
    token = client(azure.port).submit(REPORT_PDF)
    azure.down("ocr", reply)
    with pytest.raises(error):
        client(azure.port).collect(token, timeout_s=20)
    azure.up("ocr")
    assert client(azure.port).collect(token, timeout_s=20)["pages"]
    assert azure.ocr_submits == 1


def test_a_result_that_is_gone_is_lost(azure: FakeAzure) -> None:
    token = client(azure.port).submit(REPORT_PDF)
    azure._ocr_ready_at.clear()
    with pytest.raises(OcrResultLost):
        client(azure.port).collect(token, timeout_s=20)


@pytest.mark.parametrize("token", [
    "no token", base64.b64encode(b'{"version": 99, "data": {}}').decode(),
    base64.b64encode(b'{"version": 1, "data": {}}').decode()])
def test_a_token_that_cannot_be_read_is_lost(azure: FakeAzure, token: str) -> None:
    with pytest.raises(OcrResultLost):
        client(azure.port).collect(token, timeout_s=20)
    assert azure.ocr_submits == 0


@pytest.mark.parametrize(("code", "error"), [
    ("InternalServerError", OcrResultLost), ("InvalidContent", OcrUnreadable)])
def test_a_reading_that_failed_at_azure(
    azure: FakeAzure, monkeypatch: pytest.MonkeyPatch, code: str, error: type[Exception]
) -> None:
    token = client(azure.port).submit(REPORT_PDF)
    monkeypatch.setattr(azure, "_collect_ocr", lambda: _Answer(
        {"status": "failed", "error": {"code": code, "message": "x"}}))
    with pytest.raises(error, match=code):
        client(azure.port).collect(token, timeout_s=20)


def test_the_token_and_the_address_of_the_result_stay_out_of_logs_and_errors(
    azure: FakeAzure, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    token = client(azure.port).submit(REPORT_PDF)
    azure.down("ocr", Reply(status=401))
    with pytest.raises(HttpResponseError) as raised:
        client(azure.port).collect(token, timeout_s=20)
    exc = raised.value
    told = structlog.processors.format_exc_info(None, "", {"exc_info": exc})["exception"]
    for text in (caplog.text, told, repr(exc), str(vars(exc))):
        assert "analyzeResults" not in text and token not in text


def test_from_settings_returns_none_without_endpoint_or_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for k, v in {
        "FDI_DATABASE_URL": "postgresql+asyncpg://u:p@h:5432/db",
        "FDI_BROKER_URL": "amqp://guest:guest@h:5672/%2F",
        "FDI_RESULT_BACKEND": "redis://h:6379/0",
        "FDI_S3_ENDPOINT": "h:9000",
        "FDI_S3_ACCESS_KEY": "ak",
        "FDI_S3_SECRET_KEY": "sk",
        "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
    }.items():
        monkeypatch.setenv(k, v)
    settings = Settings()

    assert settings.azure_di_endpoint is None
    assert ocr.AzureOcrClient.from_settings(settings) is None


def test_from_settings_returns_client_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in {
        "FDI_DATABASE_URL": "postgresql+asyncpg://u:p@h:5432/db",
        "FDI_BROKER_URL": "amqp://guest:guest@h:5672/%2F",
        "FDI_RESULT_BACKEND": "redis://h:6379/0",
        "FDI_S3_ENDPOINT": "h:9000",
        "FDI_S3_ACCESS_KEY": "ak",
        "FDI_S3_SECRET_KEY": "sk",
        "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
        "FDI_AZURE_DI_ENDPOINT": "https://example.cognitiveservices.azure.com",
        "FDI_AZURE_DI_KEY": "secret-key",
    }.items():
        monkeypatch.setenv(k, v)
    settings = Settings()

    client = ocr.AzureOcrClient.from_settings(settings)

    assert isinstance(client, ocr.AzureOcrClient)
    assert client._endpoint == "https://example.cognitiveservices.azure.com"
    assert client._key == "secret-key"
    assert client._model == "prebuilt-layout"
    assert client._api_version == "2024-11-30"
    assert client._polling_timeout_s == 600
