"""Faults the harness injects (#15 / S10). Each one is a REAL failure at a real
seam -- a dropped TCP connection, a refused connection, an Azure-shaped error
raised under the production model-call policy -- never a mocked-out service.

* `FlakyModel`: a model behind the real `ModelCallPolicy` whose transport
  fails as Azure does (429 with Retry-After, timeouts, 5xx) on chosen calls.
* `TcpProxy`: Postgres behind a proxy the test can take down (every live
  connection reset, new ones refused) and bring back on the same port.
* `unreachable_store()`: an artifact store whose MinIO refuses connections.
* `DownVectorStore`: a vector store whose Milvus refuses every call.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import threading
from collections.abc import Callable, Sequence

import httpx
import openai

from fdi.infrastructure.llm.model_policy import ChatReply, ChatRequest, ModelCallPolicy
from fdi.modules.agents.domain.responses import AgentResponse

_REQ = httpx.Request("POST", "https://fake.openai.azure.com/openai/deployments/x/chat")


def rate_limited(retry_after: str | None = "0") -> openai.RateLimitError:
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    return openai.RateLimitError("429 Too Many Requests",
                                 response=httpx.Response(429, headers=headers, request=_REQ),
                                 body=None)


def timed_out() -> openai.APITimeoutError:
    return openai.APITimeoutError(request=_REQ)


def server_error() -> openai.InternalServerError:
    return openai.InternalServerError("503", response=httpx.Response(503, request=_REQ),
                                      body=None)


class FlakyModel:
    """A model behind the real model-call policy. `faults(i)` gives the
    exceptions the transport raises, in order, on call `i` (0-based) before
    the scripted `inner` model answers it. The policy's sleep is a no-op."""

    def __init__(self, inner: object, faults: Callable[[int], Sequence[BaseException]],
                 *, max_attempts: int = 4) -> None:
        self._inner = inner
        self._faults = faults
        self._lock = threading.Lock()
        self.calls = 0
        self.attempts = 0
        self.policy = ModelCallPolicy(max_attempts=max_attempts, sleep=lambda _s: None,
                                      rand=lambda: 0.0)

    def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
        with self._lock:
            index = self.calls
            self.calls += 1
        pending = list(self._faults(index))

        def attempt() -> AgentResponse:
            with self._lock:
                self.attempts += 1
            if pending:
                raise pending.pop(0)
            return self._inner.complete(  # type: ignore[attr-defined,no-any-return]
                messages, tools, meta=meta, require_tool=require_tool)

        # Described as the Azure client describes a chat completion (O2), so
        # a run under the harness traces full generations.
        request = ChatRequest(messages=list(messages), tools_offered=len(tools),
                              tool_choice=("required" if require_tool else "auto")
                              if tools else "none")
        resp, info = self.policy.call(attempt, meta=meta, model="gpt-test", source="agent",
                                      request=request, reply=served_reply)
        if resp.usage is not None:  # as the Azure client reports it
            resp = dataclasses.replace(
                resp, usage=dataclasses.replace(resp.usage, attempts=info.attempts,
                                                trace_id=info.trace_id,
                                                span_id=info.span_id))
        return resp


SERVED_MODEL = "gpt-test-2025-04-14"


def served_reply(resp: AgentResponse) -> ChatReply:
    """A scripted reply as Azure would report it: the served build, its
    tokens, and the reply itself."""
    usage = resp.usage
    calls = list(resp.tool_calls or [])
    return ChatReply(
        input_tokens=usage.input_tokens if usage else 0,
        output_tokens=usage.output_tokens if usage else 0,
        response_model=SERVED_MODEL, response_id="chatcmpl-harness",
        finish_reason="tool_calls" if calls else "stop", tool_calls=len(calls),
        content=resp.content or None,
        tool_calls_json=json.dumps([{"name": c.name, "arguments": dict(c.arguments)}
                                    for c in calls], default=str) if calls else None)


class TcpProxy:
    """A TCP proxy in front of a real server (Postgres). `down()` resets every
    live connection and refuses new ones; `up()` listens again on the SAME
    port. Runs on the test's event loop; `down_from_thread` lets a model call
    (which runs in a worker thread) take it down mid-run."""

    def __init__(self, target_host: str, target_port: int) -> None:
        self._target = (target_host, target_port)
        self._server: asyncio.AbstractServer | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.port = 0
        self.connections = 0

    async def start(self) -> TcpProxy:
        self._loop = asyncio.get_running_loop()
        await self.up()
        return self

    async def up(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def down(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()  # refuse new connections
        for w in list(self._writers):
            # abort(): the connection drops at once, unflushed -- what a
            # crashed server leaves the client with.
            with contextlib.suppress(Exception):
                w.transport.abort()
        self._writers.clear()
        if server is not None:
            # Only after the aborts: wait_closed() waits for live connections.
            await asyncio.wait_for(server.wait_closed(), timeout=10)

    def down_from_thread(self) -> None:
        assert self._loop is not None
        asyncio.run_coroutine_threadsafe(self.down(), self._loop).result(timeout=30)

    async def close(self) -> None:
        await self.down()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            up_reader, up_writer = await asyncio.open_connection(*self._target)
        except OSError:
            writer.close()
            return
        self._writers |= {writer, up_writer}
        self.connections += 1

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while data := await src.read(65_536):
                    dst.write(data)
                    await dst.drain()
            except Exception:  # noqa: BLE001 -- a reset ends the pipe
                pass
            finally:
                with contextlib.suppress(Exception):
                    dst.close()

        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))
        self._writers -= {writer, up_writer}


def unreachable_store(bucket: str = "test-artifacts"):  # type: ignore[no-untyped-def]
    """An ArtifactStore whose MinIO refuses connections (nothing listens on
    port 1), with no client retries -- MinIO down, as the runtime sees it."""
    import urllib3
    from minio import Minio

    from fdi.infrastructure.storage.artifact_store import ArtifactStore

    http = urllib3.PoolManager(timeout=urllib3.Timeout(connect=1, read=1),
                               retries=urllib3.Retry(total=0))
    return ArtifactStore(Minio("127.0.0.1:1", access_key="x", secret_key="x", secure=False,
                               http_client=http), bucket=bucket)


class DownVectorStore:
    """Milvus down: every call refuses the connection."""

    def _down(self, *_a: object, **_k: object) -> object:
        raise ConnectionRefusedError("milvus: connection refused (harness fault)")

    search = search_text = upsert = count = delete_document = delete_missing = _down
