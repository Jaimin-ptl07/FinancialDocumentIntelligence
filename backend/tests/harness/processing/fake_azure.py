"""An HTTP server that answers as Azure does, and fails when a scenario says so.

It serves what the product's real SDK clients call: Document Intelligence
(submit, then poll for the result) and Azure OpenAI chat completions, plus
`/vectors`, the vector store of the harness worker.

It runs on its own threads, so it answers while the test's event loop is busy,
and listens on every interface, so containers reach it at `url`.
"""

import asyncio
import hashlib
import itertools
import json
import socket
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Literal, Self
from urllib.parse import parse_qs, urlsplit

from tests.harness.processing.report import analyze_result
from tests.harness.processing.waiting import raise_or_note

Service = Literal["ocr", "chat", "vectors"]

# How long an OCR client is told to wait before it asks again, in seconds.
_POLL_SECONDS = "1"


@dataclass(frozen=True)
class Reply:
    """How one request is answered. A `status` other than 200 refuses it: no work
    is done or counted. `drop` closes the connection without an answer: "before"
    the work, which is then neither done nor counted, or "after" it."""

    status: int = 200
    retry_after: str | None = None
    drop: Literal["before", "after"] | None = None


@dataclass(frozen=True)
class _Answer:
    body: object
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)


class FakeAzure:
    """Counts the work done, so a scenario can see what was paid for twice.

    `script` queues replies for one service; each request takes the next, and a
    service with none left works normally. An OCR job that is still running
    answers its polls without taking a reply, so `script("ocr", Reply(),
    Reply(status=500))` always means: the submit works, the first collect of a
    finished result does not.

    `delay` slows a service down. The work is counted when the request arrives,
    before the wait, so a scenario can wait for the count and then kill the
    caller mid-call. An OCR submit answers at once and its result is ready after
    the delay, as at Azure.

    A mistake in this fake, or a request it does not know, must not pass for a
    network fault: leaving the `async with` raises it."""

    def __init__(self) -> None:
        self.ocr_submits = 0
        self.ocr_collects = 0
        # One hash per answered question, equal for equal requests.
        self.chat_calls: list[str] = []
        # Vector id -> the item upserted. Replaced, never changed, on a write, so
        # it can be read while a worker writes.
        self.vectors: dict[str, dict[str, object]] = {}
        self._replies: dict[Service, deque[Reply]] = {
            "ocr": deque(), "chat": deque(), "vectors": deque()}
        self._delays: dict[Service, float] = {"ocr": 0.0, "chat": 0.0, "vectors": 0.0}
        self._ocr_ready_at: dict[str, float] = {}
        self._job_ids = itertools.count(1)
        self._lock = threading.Lock()
        self._mistakes: list[Exception] = []
        self._server: _Server | None = None

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("FakeAzure is not running: use it as `async with`")
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        """The address containers use (they need `host.docker.internal`)."""
        return f"http://host.docker.internal:{self.port}"

    def script(self, service: Service, *replies: Reply) -> None:
        with self._lock:
            self._replies[service].extend(replies)

    def delay(self, service: Service, seconds: float) -> None:
        with self._lock:
            self._delays[service] = seconds

    async def __aenter__(self) -> Self:
        self._server = _Server(("0.0.0.0", 0), _handler(self), self.mistake)
        threading.Thread(target=self._server.serve_forever, args=(0.05,),
                         name="fake-azure", daemon=True).start()
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None,
                        exc: BaseException | None, tb: TracebackType | None) -> None:
        server, self._server = self._server, None
        if server is not None:
            await asyncio.to_thread(server.shutdown)
            server.server_close()
        raise_or_note("the fake Azure itself failed", self._mistakes, exc)

    def mistake(self, error: Exception) -> None:
        self._mistakes.append(error)

    # --- one request, on a server thread --------------------------------------

    def _respond(self, service: Service, work: Callable[[], _Answer]) -> _Answer | None:
        """The answer, or None to close the connection without one."""
        with self._lock:
            reply = self._replies[service].popleft() if self._replies[service] else Reply()
            wait = 0.0 if service == "ocr" else self._delays[service]
            answer: _Answer | None = None
            if reply.drop != "before" and reply.status == 200:
                answer = work()
        time.sleep(wait)
        if reply.drop is not None:
            return None
        retry = {"Retry-After": reply.retry_after} if reply.retry_after is not None else {}
        if answer is None:
            error = {"error": {"code": str(reply.status), "message": "scripted by the test"}}
            return _Answer(error, reply.status, retry)
        return _Answer(answer.body, answer.status, {**answer.headers, **retry})

    def handle(self, method: str, target: str, host: str, body: bytes) -> _Answer | None:
        url = urlsplit(target)
        path = url.path
        if method == "POST" and path.endswith(":analyze"):
            return self._respond("ocr", lambda: self._submit_ocr(path, url.query, host))
        if method == "GET" and "/analyzeResults/" in path:
            return self._ocr_result(path.rpartition("/")[2])
        if method == "POST" and path.endswith("/chat/completions"):
            return self._respond("chat", lambda: self._chat(path, body))
        if path == "/vectors":
            return self._respond("vectors", lambda: self._vectors(method, url.query, body))
        self.mistake(LookupError(f"the fake does not know {method} {path}"))
        return _Answer({"error": {"code": "404", "message": f"no {method} {path}"}}, 404)

    def _submit_ocr(self, path: str, query: str, host: str) -> _Answer:
        self.ocr_submits += 1
        job = str(next(self._job_ids))
        self._ocr_ready_at[job] = time.monotonic() + self._delays["ocr"]
        result = f"http://{host}{path.removesuffix(':analyze')}/analyzeResults/{job}?{query}"
        return _Answer(None, 202, {"Operation-Location": result, "Retry-After": _POLL_SECONDS})

    def _ocr_result(self, job: str) -> _Answer | None:
        with self._lock:
            ready_at = self._ocr_ready_at.get(job)
        if ready_at is None:
            return _Answer({"error": {"code": "NotFound", "message": "no such result"}}, 404)
        if time.monotonic() < ready_at:
            return _Answer({"status": "running"}, headers={"Retry-After": _POLL_SECONDS})
        return self._respond("ocr", self._collect_ocr)

    def _collect_ocr(self) -> _Answer:
        self.ocr_collects += 1
        return _Answer({"status": "succeeded", "analyzeResult": analyze_result()})

    def _chat(self, path: str, body: bytes) -> _Answer:
        self.chat_calls.append(hashlib.sha256(path.encode() + b"\n" + body).hexdigest())
        # A prompt that asks for JSON is the line-item mapping: map nothing. Any
        # other asks for a section's label; not OTHER, which a failed call also gives.
        wants_json = b'"json_object"' in body
        return _Answer({
            "id": f"chatcmpl-{len(self.chat_calls)}", "object": "chat.completion", "created": 0,
            "model": "fake-model",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": "{}" if wants_json else "NOTES"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
        })

    def _vectors(self, method: str, query: str, body: bytes) -> _Answer:
        if method == "POST":
            items = json.loads(body)
            self.vectors = {**self.vectors, **{item["id"]: item for item in items}}
            return _Answer({"upserted": len(items)})
        if method == "DELETE":
            doc_id = parse_qs(query)["doc_id"][0]
            kept = {k: v for k, v in self.vectors.items() if not k.startswith(f"{doc_id}:")}
            deleted, self.vectors = len(self.vectors) - len(kept), kept
            return _Answer({"deleted": deleted})
        return _Answer({"count": len(self.vectors)})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Many workers connect at once; the default queue of 5 would refuse some.
    request_queue_size = 128

    def __init__(self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler],
                 mistake: Callable[[Exception], None]) -> None:
        self._mistake = mistake
        super().__init__(address, handler)

    def handle_error(self, request: object, client_address: object) -> None:
        """A caller that was killed mid-call is a scenario; anything else is a bug here."""
        error = sys.exception()
        if isinstance(error, Exception) and not isinstance(error, ConnectionError):
            self._mistake(error)


def _handler(fake: FakeAzure) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # Send headers and body together: apart, each answer waits 40 ms for an ACK.
        wbufsize = -1

        def _serve(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            if len(body) < length:
                raise ConnectionAbortedError("the caller left while sending")
            answer = fake.handle(self.command, self.path, self.headers["Host"], body)
            if answer is None:
                self.close_connection = True
                with suppress(OSError):  # the caller may be gone already
                    self.connection.shutdown(socket.SHUT_RDWR)
                return
            payload = b"" if answer.body is None else json.dumps(answer.body).encode()
            self.send_response(answer.status)
            for name, value in answer.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_DELETE = _serve

        def log_message(self, format: str, *args: object) -> None:
            """Quiet: the scenario reads the counters."""

    return Handler
