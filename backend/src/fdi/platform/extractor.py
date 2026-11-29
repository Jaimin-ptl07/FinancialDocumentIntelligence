"""AzureOpenAIExtractorClient -- ExtractorClient backed by Azure OpenAI
(GPT), JSON mode. Lives in platform (does I/O), not pipeline: the
ExtractorClient protocol and FakeExtractorClient live in
fdi.pipeline.extractor. This module structurally satisfies that protocol
without importing it -- platform may not import pipeline per the layered
architecture contract. AzureOpenAI is imported at module level so tests
can monkeypatch fdi.platform.extractor.AzureOpenAI -- no live Azure OpenAI
call in the default suite. Reuses the SAME FDI_GPT_* settings the semantic
stage (fdi.platform.semantic) and the agent (fdi.platform.agent) already
use -- no new config."""

import json
import time

from openai import AzureOpenAI

from fdi.core.extractor import ExtractResult
from fdi.core.pricing import LlmCallUsage
from fdi.platform.agent import chat_tokens
from fdi.platform.config import Settings
from fdi.platform.model_policy import ModelCallPolicy


class AzureOpenAIExtractorClient:
    """ExtractorClient backed by Azure OpenAI, JSON mode. Lives in platform
    (does I/O)."""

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

    @property
    def model_id(self) -> str:
        """The deployment every call goes to: part of each read's cache key,
        so switching deployments makes every stored read stale (ADR-0004)."""
        return self._deployment

    def extract(self, *, system: str, user: str) -> ExtractResult:
        start = time.perf_counter()
        resp, attempts = self._policy.call(
            lambda: self._sdk.chat.completions.create(
                model=self._deployment,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format={"type": "json_object"},
                temperature=0,
            ),
            model=self._model, source="extractor", tokens=chat_tokens,
        )
        duration_ms = int((time.perf_counter() - start) * 1000)
        usage_obj = resp.usage
        usage = LlmCallUsage(
            model=self._model,
            input_tokens=usage_obj.prompt_tokens if usage_obj else 0,
            output_tokens=usage_obj.completion_tokens if usage_obj else 0,
            duration_ms=duration_ms, attempts=attempts,
        )
        content = resp.choices[0].message.content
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
        )
