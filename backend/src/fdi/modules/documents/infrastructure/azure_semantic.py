"""AzureOpenAIClient -- SemanticClient backed by Azure OpenAI (GPT).

Lives in `platform` (does I/O), not `pipeline`: the `SemanticClient` protocol,
`SemanticStage`, and `FakeSemanticClient` live in `fdi.modules.documents.ports.semantic`. This
module structurally satisfies that protocol without importing it -- `platform`
may not import `pipeline` per the layered architecture contract.

`AzureOpenAI` is imported at module level (rather than inside `classify`) so
tests can monkeypatch
`fdi.modules.documents.infrastructure.azure_semantic.AzureOpenAI` with a fake
-- no live Azure OpenAI call in the suite.
"""

import time

from openai import AzureOpenAI

from fdi.infrastructure.llm.model_policy import (
    ChatRequest,
    ModelCallPolicy,
    call_usage,
    chat_reply,
    effective_model,
)
from fdi.modules.documents.domain.semantic import ClassifyResult
from fdi.platform.config import Settings
from fdi.shared.llm.call import CallMeta


class AzureOpenAIClient:
    """SemanticClient backed by Azure OpenAI. Lives in platform (does I/O)."""

    def __init__(
        self, *, endpoint: str, key: str, deployment: str, model: str, api_version: str,
        policy: ModelCallPolicy | None = None,
    ) -> None:
        # S10: the SDK's own retries are off; the model-call policy retries
        # (fdi.infrastructure.llm.model_policy), with the policy's per-call timeout.
        self._policy = policy or ModelCallPolicy()
        self._sdk = AzureOpenAI(azure_endpoint=endpoint, api_key=key, api_version=api_version,
                                max_retries=0, timeout=self._policy.timeout_seconds)
        self._deployment = deployment
        self._model = model

    def classify(self, heading: str, text: str, *, meta: CallMeta,
                 system: str) -> ClassifyResult:
        """`system` is the classifier's system prompt text -- the caller's
        pinned version of `semantic_classify` (registry R2), not a constant."""
        start = time.perf_counter()
        messages: list[dict[str, object]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": f"Heading: {heading}\n\n{text}"},
        ]
        deployment, model, temperature = effective_model(
            meta, deployment=self._deployment, model=self._model)
        resp, info = self._policy.call(
            lambda: self._sdk.chat.completions.create(
                model=deployment,
                messages=messages,  # type: ignore[arg-type]  # SDK's closed TypedDicts
                temperature=temperature,
            ),
            meta=meta, model=model, deployment=deployment,
            source="semantic_classify",
            request=ChatRequest(messages=messages, temperature=temperature),
            reply=chat_reply,
        )
        content = resp.choices[0].message.content
        label = (content or "").strip().upper()
        return ClassifyResult(
            label=label,
            usage=call_usage(resp, model=model, deployment=deployment, start=start,
                             info=info, choice=meta.model),
        )

    @staticmethod
    def from_settings(settings: "Settings") -> "AzureOpenAIClient | None":
        if not settings.gpt_endpoint or not settings.gpt_key:
            return None
        return AzureOpenAIClient(
            endpoint=settings.gpt_endpoint,
            key=settings.gpt_key,
            deployment=settings.gpt_deployment,
            model=settings.gpt_model,
            api_version=settings.gpt_api_version,
            policy=ModelCallPolicy.from_settings(settings),
        )
