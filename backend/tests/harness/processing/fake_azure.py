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
from collections import Counter, deque
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Final, Literal, Self
from urllib.parse import parse_qs, urlsplit

from fdi.modules.documents.domain.semantic import CHECK_HEADING
from fdi.modules.facts.domain.fog.mapping import CHECK_QUESTION
from tests.harness.processing.report import analyze_result
from tests.harness.processing.stand_ins import KILL_CALLER_HEADER
from tests.harness.processing.waiting import raise_or_note

Service = Literal["ocr", "chat", "vectors"]

# How long an OCR client is told to wait before it asks again, in seconds.
_POLL_SECONDS = "1"


@dataclass(frozen=True)
class Reply:
    """How one request is answered. A `status` other than 200 refuses it: no work
    is done or counted. `drop` closes the connection without an answer: "before"
    the work, which is then neither done nor counted, or "after" it. `wait` delays
    this one answer, in seconds. `kill_caller` makes the process that reads the
    answer die at once; only the harness's vector store client obeys it."""

    status: int = 200
    retry_after: str | None = None
    drop: Literal["before", "after"] | None = None
    wait: float = 0.0
    kill_caller: bool = False


class UnusedReplies(LookupError):
    """A fault a scenario scripted never happened: no request came to take it."""


def _anything(_: bytes) -> bool:
    return True


def asks_for_a_label(body: bytes) -> bool:
    """Whether a chat request classifies a section (`semantic`). The only other
    question processing asks is the line-item mapping, which wants JSON."""
    return b'"json_object"' not in body


# What only a request has that asks whether Azure answers at all, as it stands in the body.
# One entry for each step that makes such a check.
_CHECKS: Final = (
    json.dumps(f"Heading: {CHECK_HEADING}\n\n").encode(), json.dumps(CHECK_QUESTION).encode())


def is_check(body: bytes) -> bool:
    return any(text in body for text in _CHECKS)


@dataclass
class Questions:
    """What one kind of question came to. One hash per question, equal for equal
    requests: those that arrived, and those answered, which are paid for."""

    asked: list[str] = field(default_factory=list)
    answered: list[str] = field(default_factory=list)
    faulted: int = 0


@dataclass(frozen=True)
class _Down:
    reply: Reply
    only: Callable[[bytes], bool]


@dataclass(frozen=True)
class _Delay:
    seconds: float = 0.0
    only: Callable[[bytes], bool] = _anything


@dataclass(frozen=True)
class _Answer:
    body: object
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Hold:
    only: Callable[[bytes], bool]
    over: threading.Event = field(default_factory=threading.Event)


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

    `down` gives every request of a service the same reply until `up`. `hold` leaves
    its callers waiting for an answer, their work counted, until `release`.

    A mistake in this fake, a request it does not know, or a scripted reply nobody
    took must not pass for a network fault or for a fault survived: leaving the
    `async with` raises it."""

    def __init__(self) -> None:
        self.ocr_submits = 0
        self.ocr_collects = 0
        # Times a caller asked for a result that was not ready: proof that it
        # knows its submission was accepted.
        self.ocr_polls = 0
        # Apart, because their steps run side by side.
        self.labels = Questions()
        self.mappings = Questions()
        # Of no section or line, and made as often as a step needs one. Not in
        # `chat_requests` and `chat_calls`.
        self.checks = Questions()
        # Vector id -> the item upserted. Replaced, never changed, on a write, so
        # it can be read while a worker writes.
        self.vectors: dict[str, dict[str, object]] = {}
        self._replies: dict[Service, deque[Reply]] = {
            "ocr": deque(), "chat": deque(), "vectors": deque()}
        self._delays: dict[Service, _Delay] = {}
        self._down: dict[Service, _Down] = {}
        self._holds: dict[Service, _Hold] = {}
        # Requests answered by a scripted or lasting reply, not normally.
        self.faulted: Counter[Service] = Counter()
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

    @property
    def chat_requests(self) -> list[str]:
        return self.labels.asked + self.mappings.asked

    @property
    def chat_calls(self) -> list[str]:
        """Those answered."""
        return self.labels.answered + self.mappings.answered

    def _questions(self, body: bytes) -> Questions:
        if is_check(body):
            return self.checks
        return self.labels if asks_for_a_label(body) else self.mappings

    def vectors_of(self, doc_id: str) -> set[str]:
        """The ids of the Report's chunks that are stored."""
        prefix = f"{doc_id}:"
        return {key.removeprefix(prefix) for key in self.vectors if key.startswith(prefix)}

    # --- faults ---------------------------------------------------------------

    def script(self, service: Service, *replies: Reply) -> None:
        for reply in replies:
            _check_kill(service, reply)
        with self._lock:
            self._replies[service].extend(replies)

    def delay(self, service: Service, seconds: float, *,
              only: Callable[[bytes], bool] = _anything) -> None:
        """Delay the answers of `service`, or of those requests whose body `only` picks."""
        with self._lock:
            self._delays[service] = _Delay(seconds, only)

    def down(self, service: Service, reply: Reply = Reply(status=503), *,  # noqa: B008
             only: Callable[[bytes], bool] = _anything) -> None:
        """Give every request, or those whose body `only` picks, the same reply."""
        _check_kill(service, reply)
        with self._lock:
            self._down[service] = _Down(reply, only)

    def up(self, service: Service) -> None:
        with self._lock:
            self._down.pop(service, None)

    def hold(self, service: Service, *, only: Callable[[bytes], bool] = _anything) -> None:
        """Answer nobody, or none of those requests whose body `only` picks."""
        with self._lock:
            self._holds[service] = _Hold(only)

    def release(self, service: Service) -> None:
        with self._lock:
            hold = self._holds.pop(service, None)
        if hold is not None:
            hold.over.set()

    def _release_all(self) -> None:
        for service in list(self._holds):
            self.release(service)

    def clear_script(self) -> None:
        """Drop the scripted replies nobody took."""
        with self._lock:
            for replies in self._replies.values():
                replies.clear()

    def check_script_used(self) -> None:
        """Raises `UnusedReplies` if a scripted reply was not taken."""
        with self._lock:
            unused = [f"{service}: {len(replies)}"
                      for service, replies in self._replies.items() if replies]
        if unused:
            raise UnusedReplies(f"scripted replies nobody took -- {', '.join(unused)}")

    def reset(self) -> None:
        """Work normally again and count from zero. What is stored stays."""
        self.clear_script()
        with self._lock:
            self._delays.clear()
            self._down.clear()
            self.faulted = Counter()
            self.ocr_submits = self.ocr_collects = self.ocr_polls = 0
            self.labels, self.mappings, self.checks = Questions(), Questions(), Questions()
        self._release_all()

    async def __aenter__(self) -> Self:
        self._server = _Server(("0.0.0.0", 0), _handler(self), self.mistake)
        threading.Thread(target=self._server.serve_forever, args=(0.05,),
                         name="fake-azure", daemon=True).start()
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None,
                        exc: BaseException | None, tb: TracebackType | None) -> None:
        server, self._server = self._server, None
        self._release_all()
        if server is not None:
            await asyncio.to_thread(server.shutdown)
            server.server_close()
        try:
            self.check_script_used()
        except UnusedReplies as unused:
            self.mistake(unused)
        self.check_mistakes(exc)

    def check_mistakes(self, own: BaseException | None = None) -> None:
        """Raise what went wrong in the fake itself since the last check, or note it
        on the test's `own` error."""
        mistakes, self._mistakes = self._mistakes, []
        raise_or_note("the fake Azure itself failed", mistakes, own)

    def mistake(self, error: Exception) -> None:
        self._mistakes.append(error)

    # --- one request, on a server thread --------------------------------------

    def _respond(self, service: Service, work: Callable[[], _Answer],
                 body: bytes = b"") -> _Answer | None:
        """The answer, or None to close the connection without one."""
        with self._lock:
            reply = self._next_reply(service, body)
            # An OCR submit answers at once: its delay is the job's.
            delay = _Delay() if service == "ocr" else self._delays.get(service, _Delay())
            answer: _Answer | None = None
            if reply.drop != "before" and reply.status == 200:
                answer = work()
        time.sleep(reply.wait + (delay.seconds if delay.only(body) else 0.0))
        with self._lock:
            hold = self._holds.get(service)
        if hold is not None and hold.only(body):
            hold.over.wait()
        if reply.drop is not None:
            return None
        extra = {"Retry-After": reply.retry_after} if reply.retry_after is not None else {}
        if reply.kill_caller:
            extra[KILL_CALLER_HEADER] = "1"
        if answer is None:
            error = {"error": {"code": str(reply.status), "message": "scripted by the test"}}
            return _Answer(error, reply.status, extra)
        return _Answer(answer.body, answer.status, {**answer.headers, **extra})

    def _next_reply(self, service: Service, body: bytes) -> Reply:
        down = self._down.get(service)
        if self._replies[service]:
            reply = self._replies[service].popleft()
        elif down is not None and down.only(body):
            reply = down.reply
        else:
            reply = Reply()
        if reply != Reply():
            self.faulted[service] += 1
            if service == "chat":
                self._questions(body).faulted += 1
        return reply

    def handle(self, method: str, target: str, host: str, body: bytes) -> _Answer | None:
        url = urlsplit(target)
        path = url.path
        if method == "POST" and path.endswith(":analyze"):
            return self._respond("ocr", lambda: self._submit_ocr(path, url.query, host))
        if method == "GET" and "/analyzeResults/" in path:
            return self._ocr_result(path.rpartition("/")[2])
        if method == "POST" and path.endswith("/chat/completions"):
            question = hashlib.sha256(path.encode() + b"\n" + body).hexdigest()
            with self._lock:
                self._questions(body).asked.append(question)
            return self._respond("chat", lambda: self._chat(question, body), body)
        if path == "/vectors" and method in ("GET", "POST", "DELETE"):
            return self._respond("vectors", lambda: self._vectors(method, url.query, body),
                                 body)
        self.mistake(LookupError(f"the fake does not know {method} {path}"))
        return _Answer({"error": {"code": "404", "message": f"no {method} {path}"}}, 404)

    def _submit_ocr(self, path: str, query: str, host: str) -> _Answer:
        self.ocr_submits += 1
        job = str(next(self._job_ids))
        self._ocr_ready_at[job] = time.monotonic() + self._delays.get("ocr", _Delay()).seconds
        result = f"http://{host}{path.removesuffix(':analyze')}/analyzeResults/{job}?{query}"
        return _Answer(None, 202, {"Operation-Location": result, "Retry-After": _POLL_SECONDS})

    def _ocr_result(self, job: str) -> _Answer | None:
        with self._lock:
            ready_at = self._ocr_ready_at.get(job)
            down = "ocr" in self._down
        if ready_at is None:
            return _Answer({"error": {"code": "NotFound", "message": "no such result"}}, 404)
        if time.monotonic() < ready_at and not down:
            with self._lock:
                self.ocr_polls += 1
            return _Answer({"status": "running"}, headers={"Retry-After": _POLL_SECONDS})
        return self._respond("ocr", self._collect_ocr)

    def _collect_ocr(self) -> _Answer:
        self.ocr_collects += 1
        return _Answer({"status": "succeeded", "analyzeResult": analyze_result()})

    def _chat(self, question: str, body: bytes) -> _Answer:
        self._questions(body).answered.append(question)
        # A mapping maps nothing. A label is not OTHER, which a failed call also gives.
        answer = "NOTES" if asks_for_a_label(body) else "{}"
        return _Answer({
            "id": f"chatcmpl-{len(self.chat_calls)}", "object": "chat.completion", "created": 0,
            "model": "fake-model",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": answer}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
        })

    def _vectors(self, method: str, query: str, body: bytes) -> _Answer:
        if method == "POST":
            items = json.loads(body)
            self.vectors = {**self.vectors, **{item["id"]: item for item in items}}
            return _Answer({"upserted": len(items)})
        if method == "DELETE":
            doc_id = parse_qs(query)["doc_id"][0]
            keep = json.loads(body or b"[]")
            kept = {k: v for k, v in self.vectors.items()
                    if k in keep or not k.startswith(f"{doc_id}:")}
            deleted, self.vectors = len(self.vectors) - len(kept), kept
            return _Answer({"deleted": deleted})
        return _Answer({"count": len(self.vectors)})


def _check_kill(service: Service, reply: Reply) -> None:
    if reply.kill_caller and service != "vectors":
        raise ValueError("only the vector store's client obeys `kill_caller`")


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
            if self.command != "HEAD":  # its answer has no body
                self.wfile.write(payload)

        do_GET = do_POST = do_DELETE = do_PUT = do_PATCH = do_HEAD = _serve

        def log_message(self, format: str, *args: object) -> None:
            """Quiet: the scenario reads the counters."""

    return Handler
