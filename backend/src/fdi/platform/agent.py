"""AzureOpenAIAgentClient -- AgentClient backed by Azure OpenAI (GPT).
Lives in platform (does I/O), not pipeline: the AgentClient protocol and
FakeAgentClient live in fdi.pipeline.agent. This module structurally
satisfies that protocol without importing it -- platform may not import
pipeline per the layered architecture contract. AzureOpenAI is imported at
module level so tests can monkeypatch fdi.platform.agent.AzureOpenAI -- no
live Azure OpenAI call in the default suite. Reuses the SAME FDI_GPT_*
settings the semantic stage (fdi.platform.semantic) already uses -- no new
config."""

import json
import time

from openai import AzureOpenAI

from fdi.core.agent import AgentResponse, ToolCall
from fdi.core.llm_call import CallMeta, ModelChoice
from fdi.core.pricing import LlmCallUsage, llm_cost_usd
from fdi.platform.config import Settings
from fdi.platform.model_policy import CallInfo, ChatReply, ChatRequest, ModelCallPolicy


class AzureOpenAIAgentClient:
    """AgentClient backed by Azure OpenAI. Lives in platform (does I/O)."""

    def __init__(
        self, *, endpoint: str, key: str, deployment: str, model: str, api_version: str,
        policy: ModelCallPolicy | None = None,
    ) -> None:
        # S10: the SDK's own retries are off; the model-call policy retries
        # (fdi.platform.model_policy), with the policy's per-call timeout.
        self._policy = policy or ModelCallPolicy()
        self._sdk = AzureOpenAI(azure_endpoint=endpoint, api_key=key, api_version=api_version,
                                max_retries=0, timeout=self._policy.timeout_seconds)
        self._deployment = deployment
        self._model = model

    def complete(
        self, messages: list[dict[str, object]], tools: list[dict[str, object]], *,
        meta: CallMeta, require_tool: bool = False,
    ) -> AgentResponse:
        start = time.perf_counter()
        # The generated overloads declare `messages`/`tools` against the SDK's
        # own closed TypedDict param shapes, not the generic
        # list[dict[str, object]] this seam's Protocol (fdi.pipeline.agent.
        # AgentClient) uses so pipeline code never imports an openai type --
        # the same "SDK stub is narrower than what the wire protocol actually
        # accepts" mismatch fdi.platform.ocr.py's begin_analyze_document call
        # already carries a type: ignore[call-overload] for.
        # No tools (the eval's LLM judge): Azure rejects an empty `tools` list
        # and a `tool_choice` with nothing to choose from, so send neither.
        # `require_tool`: "required" makes the model call a tool instead of
        # answering -- with "auto" GPT-4.1 answered research tasks from its
        # own knowledge, calling nothing, so no claim had any Evidence.
        deployment, model, temperature = effective_model(
            meta, deployment=self._deployment, model=self._model)
        choice = "required" if require_tool else "auto"
        tooling: dict[str, object] = {"tools": tools, "tool_choice": choice} if tools else {}
        resp, info = self._policy.call(
            lambda: self._sdk.chat.completions.create(  # type: ignore[call-overload]
                model=deployment, messages=messages, temperature=temperature, **tooling,
            ),
            meta=meta, model=model, deployment=deployment, source="agent",
            request=ChatRequest(messages=messages, tools_offered=len(tools),
                                tool_choice=choice if tools else "none",
                                temperature=temperature),
            reply=chat_reply,
        )
        msg = resp.choices[0].message
        usage = call_usage(resp, model=model, deployment=deployment, start=start, info=info,
                           tool_calls=len(msg.tool_calls or []), choice=meta.model)
        if msg.tool_calls:
            calls = []
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    # Malformed model output. Do NOT crash the loop --
                    # produce a ToolCall whose args execute_tool's own
                    # pydantic validation will reject the normal way (the
                    # expected fields are simply absent from this dict).
                    args = {"_malformed_json": tc.function.arguments}
                calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
            return AgentResponse(tool_calls=calls, usage=usage)
        return AgentResponse(content=msg.content or "", usage=usage)

    @staticmethod
    def from_settings(settings: "Settings") -> "AzureOpenAIAgentClient | None":
        if not settings.gpt_endpoint or not settings.gpt_key:
            return None
        return AzureOpenAIAgentClient(
            endpoint=settings.gpt_endpoint, key=settings.gpt_key,
            deployment=settings.gpt_deployment, model=settings.gpt_model,
            api_version=settings.gpt_api_version,
            policy=ModelCallPolicy.from_settings(settings),
        )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def chat_reply(resp: object) -> ChatReply:
    """A chat completion as its `model.call` span describes it (O2): tokens,
    what Azure says it served, and the reply. Read defensively -- a test's
    fake SDK reply may carry only some of it."""
    usage = getattr(resp, "usage", None)
    choices = getattr(resp, "choices", None) or []
    first = choices[0] if choices else None
    msg = getattr(first, "message", None)
    calls = list(getattr(msg, "tool_calls", None) or [])
    calls_json = json.dumps([
        {"id": getattr(c, "id", None), "name": getattr(c.function, "name", None),
         "arguments": getattr(c.function, "arguments", None)}
        for c in calls if getattr(c, "function", None) is not None],
        ensure_ascii=False) if calls else None
    return ChatReply(
        input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0,
        output_tokens=int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0,
        response_model=_text(getattr(resp, "model", None)),
        response_id=_text(getattr(resp, "id", None)),
        finish_reason=_text(getattr(first, "finish_reason", None)),
        system_fingerprint=_text(getattr(resp, "system_fingerprint", None)),
        tool_calls=len(calls), content=_text(getattr(msg, "content", None)),
        tool_calls_json=calls_json)


def effective_model(meta: CallMeta, *, deployment: str, model: str) -> tuple[str, str, float]:
    """(deployment, model, temperature) a call runs with: the pinned model
    config's when `meta.model` is set (registry R2), else the client's own
    settings at temperature 0, exactly as before."""
    if meta.model is None:
        return deployment, model, 0.0
    return meta.model.deployment, meta.model.model, meta.model.temperature


def call_usage(resp: object, *, model: str, deployment: str, start: float, info: CallInfo,
               tool_calls: int = 0, choice: ModelChoice | None = None) -> LlmCallUsage:
    """A chat completion's ledger facts: tokens, time since `start`, the
    policy's attempts and span ids, and what Azure says it served (`model`
    is the build, e.g. gpt-4.1-2025-04-14; read defensively -- a test's fake
    SDK reply may not carry it)."""
    usage = getattr(resp, "usage", None)
    choices = getattr(resp, "choices", None) or []
    served = getattr(resp, "model", None)
    finish = getattr(choices[0], "finish_reason", None) if choices else None
    input_tokens = int(usage.prompt_tokens or 0) if usage else 0
    output_tokens = int(usage.completion_tokens or 0) if usage else 0
    cost_usd = None if choice is None else llm_cost_usd(
        input_tokens, output_tokens, choice.input_usd_per_mtok, choice.output_usd_per_mtok)
    return LlmCallUsage(
        model=model, input_tokens=input_tokens, output_tokens=output_tokens,
        duration_ms=int((time.perf_counter() - start) * 1000), attempts=info.attempts,
        deployment=deployment or None,
        model_version=served if isinstance(served, str) and served else None,
        finish_reason=finish if isinstance(finish, str) and finish else None,
        tool_calls=tool_calls, trace_id=info.trace_id, span_id=info.span_id,
        model_config_version=choice.version if choice else None, cost_usd=cost_usd,
    )
