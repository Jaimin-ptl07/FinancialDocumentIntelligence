"""AzureOcrClient over the real SDK, against a local server that answers as Azure does.

What matters is the number of times a PDF is sent: each may be charged for."""

import base64
import http.server
import logging
import socket
import socketserver
import threading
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


@pytest.mark.parametrize("status", [400, 401, 408, 413, 429, 503])
def test_a_refused_submit_is_not_sent_again(azure: FakeAzure, status: int) -> None:
    """Not even when Azure says when to come back."""
    azure.script("ocr", Reply(status=status, retry_after="0"))
    with pytest.raises(HttpResponseError) as raised:
        client(azure.port).submit(REPORT_PDF)
    assert raised.value.status_code == status
    assert (azure.faulted["ocr"], azure.ocr_submits) == (1, 0)


@pytest.mark.parametrize("status", [500, 502, 504])
def test_a_server_error_does_not_say_that_the_pdf_was_not_accepted(
    azure: FakeAzure, status: int
) -> None:
    azure.script("ocr", Reply(status=status, retry_after="0"))
    with pytest.raises(OcrUncertain) as raised:
        client(azure.port).submit(REPORT_PDF)
    assert raised.value.azure_away
    assert azure.faulted["ocr"] == 1


class Raw(socketserver.ThreadingTCPServer):
    """Answers a PDF with exactly these bytes, and a question with a result."""

    daemon_threads = True

    def __init__(self, reply: str) -> None:
        super().__init__(("127.0.0.1", 0), _RawHandler)
        self.port: int = self.server_address[1]
        self.reply = reply.replace("\n", "\r\n").replace("HERE", f"http://127.0.0.1:{self.port}")
        self.pdfs = 0

    def __enter__(self) -> "Raw":
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()
        self.server_close()


class _RawHandler(http.server.BaseHTTPRequestHandler):
    server: Raw

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.pdfs += 1
        self.wfile.write(self.server.reply.encode())
        self.close_connection = True

    def do_GET(self) -> None:
        body = b'{"status": "succeeded", "analyzeResult": {"content": "x", "pages": []}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None: ...


PAGE = "Content-Type: text/html\nContent-Length: 6\n\n<html>"
CUT_OFF = "Content-Type: application/json\nContent-Length: 900\n\n{\"err"


@pytest.mark.parametrize("body", [PAGE, CUT_OFF])
@pytest.mark.parametrize(("status", "error"), [
    (429, HttpResponseError), (502, OcrUncertain), (503, HttpResponseError),
    (504, OcrUncertain)])
def test_the_status_decides_whatever_the_body_is(
    status: int, error: type[Exception], body: str
) -> None:
    """A gateway answers in HTML, and a reply can break off: the SDK fails on both."""
    with Raw(f"HTTP/1.1 {status} X\n{body}") as server:
        with pytest.raises(error) as raised:
            client(server.port).submit(REPORT_PDF)
        assert server.pdfs == 1
    assert getattr(raised.value, "status_code", status) == status


@pytest.mark.parametrize("body", [PAGE, CUT_OFF])
def test_an_accepted_pdf_is_collected_whatever_the_body_is(body: str) -> None:
    with Raw(f"HTTP/1.1 202 X\nOperation-Location: HERE/result/1\n{body}") as server:
        token = client(server.port).submit(REPORT_PDF)
        assert client(server.port).collect(token, timeout_s=5)["content"] == "x"
        assert server.pdfs == 1


def test_an_accepted_pdf_whose_token_cannot_be_made_is_uncertain(
    azure: FakeAzure, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After an update of the SDK, say. Taken for a refusal it would be sent again."""
    def changed(accepted: object) -> str:
        raise AttributeError("the SDK has changed")

    monkeypatch.setattr(ocr, "_token", changed)
    with pytest.raises(OcrUncertain) as raised:
        client(azure.port).submit(REPORT_PDF)
    assert azure.ocr_submits == 1 and not raised.value.azure_away


@pytest.mark.parametrize("status", [307, 308])
def test_a_redirect_does_not_send_the_pdf_twice(status: int) -> None:
    with Raw(f"HTTP/1.1 {status} X\nLocation: HERE/there\nContent-Length: 0\n\n") as server:
        with pytest.raises(HttpResponseError):
            client(server.port).submit(REPORT_PDF)
        assert server.pdfs == 1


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
    with pytest.raises(OcrUncertain) as raised:
        client(azure.port).submit(REPORT_PDF)
    assert not raised.value.azure_away, "it answered"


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


def test_an_azure_that_hangs_is_not_taken_for_one_that_still_reads(azure: FakeAzure) -> None:
    token = client(azure.port).submit(REPORT_PDF)
    azure.down("ocr", Reply(wait=3))
    with pytest.raises(ServiceResponseError):
        client(azure.port).collect(token, timeout_s=1.2)


@pytest.mark.parametrize("last", [Reply(status=503, retry_after="5"), Reply(wait=5)])
def test_one_failure_at_the_end_does_not_hide_that_azure_still_reads(
    azure: FakeAzure, last: Reply
) -> None:
    azure.delay("ocr", 60)
    token = client(azure.port).submit(REPORT_PDF)
    fails = threading.Timer(1.0, azure.down, ("ocr", last))
    fails.start()
    with pytest.raises(TimeoutError):
        client(azure.port).collect(token, timeout_s=2.5)
    fails.join()
    assert azure.ocr_polls >= 1


def test_an_azure_that_goes_away_while_it_reads_is_not_taken_for_slow(
    azure: FakeAzure,
) -> None:
    azure.delay("ocr", 60)
    token = client(azure.port).submit(REPORT_PDF)
    fails = threading.Timer(0.5, azure.down, ("ocr", Reply(status=503)))
    fails.start()
    with pytest.raises(HttpResponseError):
        client(azure.port).collect(token, timeout_s=20)
    fails.join()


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
