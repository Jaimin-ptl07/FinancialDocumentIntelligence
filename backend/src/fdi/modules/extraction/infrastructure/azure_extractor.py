"""AzureOpenAIExtractorClient -- ExtractorClient backed by Azure OpenAI
(GPT), JSON mode. Lives in extraction's `infrastructure/` (does I/O): the
ExtractorClient protocol and FakeExtractorClient live in
fdi.modules.extraction.services.extractor. This module structurally satisfies
that protocol without importing it (rule 2: `infrastructure` sits below the
services). AzureOpenAI is imported at module level so tests
can monkeypatch fdi.modules.extraction.infrastructure.azure_extractor.AzureOpenAI --
no live Azure OpenAI
call in the default suite. Reuses the SAME FDI_GPT_* settings the semantic
stage (fdi.modules.documents.infrastructure.azure_semantic) and the agent
(fdi.modules.agents.infrastructure.azure_agent) already use -- no new config."""

import json
import time
from dataclasses import replace

from openai import AzureOpenAI

from fdi.core.config import Settings
from fdi.infrastructure.llm.model_policy import (
    ChatRequest,
    ModelCallPolicy,
    call_usage,
    chat_reply,
    effective_model,
)
from fdi.modules.extraction.domain.batches import DEFAULT_CALL_LIMITS, CallLimits
from fdi.modules.extraction.domain.extractor import ExtractResult
from fdi.shared.llm.call import CallMeta


class AzureOpenAIExtractorClient:
    """ExtractorClient backed by Azure OpenAI, JSON mode (does I/O)."""

    def __init__(
        self, *, endpoint: str, key: str, deployment: str, model: str, api_version: str,
        policy: ModelCallPolicy | None = None, call_limits: CallLimits = DEFAULT_CALL_LIMITS,
    ) -> None:
        # How the engine divides a group's Fields into calls (#184): carried
        # here, like `model_id`, so planning and reading use the same limits.
        self.call_limits = call_limits
        # S10: the SDK's own retries are off; the model-call policy retries
        # (fdi.infrastructure.llm.model_policy), with the policy's per-call timeout.
        self._policy = policy or ModelCallPolicy()
        self._sdk = AzureOpenAI(azure_endpoint=endpoint, api_key=key, api_version=api_version,
                                max_retries=0, timeout=self._policy.timeout_seconds)
        self._deployment = deployment
        self._model = model

    @property
    def model_id(self) -> str:
        """The deployment every call goes to: part of each read's cache key,
        so switching deployments makes every stored read stale (ADR-0004)."""
        return self._deployment

    def extract(self, *, system: str, user: str, meta: CallMeta) -> ExtractResult:
        start = time.perf_counter()
        messages: list[dict[str, object]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        # JSON mode: the reply is parsed as one object, whatever the caller's
        # CallMeta says.
        meta = replace(meta, json_reply=True)
        deployment, model, temperature = effective_model(
            meta, deployment=self._deployment, model=self._model)
        resp, info = self._policy.call(
            lambda: self._sdk.chat.completions.create(  # type: ignore[call-overload]
                model=deployment,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=temperature,
            ),
            meta=meta, model=model, deployment=deployment, source="extractor",
            request=ChatRequest(messages=messages, temperature=temperature),
            reply=chat_reply,
        )
        usage = call_usage(resp, model=model, deployment=deployment, start=start, info=info,
                           choice=meta.model)
        # Also of a reply that holds no message: it is paid for, so its usage must be told.
        content = chat_reply(resp).content
        if not content:
            return ExtractResult(data={}, usage=usage)
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            return ExtractResult(data={}, usage=usage)
        return ExtractResult(
            data=parsed if isinstance(parsed, dict) else {}, usage=usage
        )

    @staticmethod
    def from_settings(settings: "Settings") -> "AzureOpenAIExtractorClient | None":
        if not settings.gpt_endpoint or not settings.gpt_key:
            return None
        return AzureOpenAIExtractorClient(
            endpoint=settings.gpt_endpoint, key=settings.gpt_key,
            deployment=settings.gpt_deployment, model=settings.gpt_model,
            api_version=settings.gpt_api_version,
            policy=ModelCallPolicy.from_settings(settings),
            call_limits=CallLimits(
                max_fields_per_call=settings.extraction_max_fields_per_call,
                follow_up_rounds=settings.extraction_follow_up_rounds),
        )
