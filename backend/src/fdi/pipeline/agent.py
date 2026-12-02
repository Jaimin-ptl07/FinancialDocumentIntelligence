"""The AgentClient seam: complete(messages, tools, *, meta) -> AgentResponse.
AzureOpenAIAgentClient (fdi.platform.agent, does I/O) structurally satisfies
this without importing it -- platform may not import pipeline. FakeAgentClient
lives here for tests: no live Azure OpenAI call anywhere in the default suite.
complete() is SYNCHRONOUS, matching SemanticClient.classify /
EmbeddingClient.embed -- the established convention for external-API client
protocols in this codebase (design spec decision 4).

`meta` (a `CallMeta`, LLM observability O1) is REQUIRED: every call says what
it is -- operation, prompt, agent, task, step -- so the usage ledger and the
trace can break a run's calls down. The fake refuses a call without it, so a
call site that forgets fails in the default suite, not in production."""

from typing import Protocol, runtime_checkable

from fdi.core.agent import AgentResponse
from fdi.core.llm_call import CallMeta


@runtime_checkable
class AgentClient(Protocol):
    def complete(
        self, messages: list[dict[str, object]], tools: list[dict[str, object]], *,
        meta: CallMeta, require_tool: bool = False,
    ) -> AgentResponse:
        """One model turn. `require_tool` makes the model call one of `tools`
        rather than answer -- an agent's first turn, so it looks before it
        speaks (without it GPT-4.1 answered research tasks from memory)."""
        ...


class FakeAgentClient:
    """Replays a pre-scripted list of AgentResponses, one per call, in
    order. Raises AssertionError (not IndexError) if answer_question calls
    it more times than scripted -- a loud, test-diagnosable failure rather
    than a confusing exception deep in dict/list machinery."""

    def __init__(self, responses: list[AgentResponse]) -> None:
        self._responses = responses
        self._next = 0
        self.calls: list[tuple[list[dict[str, object]], list[dict[str, object]]]] = []
        self.metas: list[CallMeta] = []
        # Per call: whether a tool call was required (`require_tool`).
        self.required: list[bool] = []

    def complete(
        self, messages: list[dict[str, object]], tools: list[dict[str, object]], *,
        meta: CallMeta | None = None, require_tool: bool = False,
    ) -> AgentResponse:
        self.metas.append(require_meta(meta))
        self.calls.append((messages, tools))
        self.required.append(require_tool)
        if self._next >= len(self._responses):
            raise AssertionError(
                f"FakeAgentClient exhausted: {len(self._responses)} scripted "
                f"response(s), call {len(self.calls)} requested"
            )
        resp = self._responses[self._next]
        self._next += 1
        return resp


def require_meta(meta: object) -> CallMeta:
    """A test double's check that its caller said what the call is."""
    if not isinstance(meta, CallMeta):
        raise AssertionError(f"model call without CallMeta (meta={meta!r}): every call "
                             "site must pass meta=...")
    return meta
