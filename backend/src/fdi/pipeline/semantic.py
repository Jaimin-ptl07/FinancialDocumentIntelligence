"""The SemanticClient seam: a `classify(heading, text, *, meta, system) ->
ClassifyResult` protocol (`meta`: the call's `CallMeta`, required -- LLM
observability O1; `system`: the classifier's system prompt text, the run's
pinned version -- registry R2).

`AzureOpenAIClient` (platform, does I/O) structurally satisfies this without
importing it -- `platform` may not import `pipeline`. `FakeSemanticClient`
lives here for tests: no live Azure OpenAI call anywhere in the suite.
"""

from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from fdi.core.llm_call import CallMeta
from fdi.core.semantic import ClassifyResult, SectionType
from fdi.pipeline.agent import require_meta


@runtime_checkable
class SemanticClient(Protocol):
    def classify(self, heading: str, text: str, *, meta: CallMeta,
                 system: str) -> ClassifyResult: ...


class FakeSemanticClient:
    def __init__(self, labels: Mapping[str, str]) -> None:
        self._labels = labels
        self.calls = 0
        self.seen: list[tuple[str, str]] = []
        self.metas: list[CallMeta] = []
        self.systems: list[str] = []

    def classify(self, heading: str, text: str, *,
                 meta: CallMeta | None = None, system: str = "") -> ClassifyResult:
        self.metas.append(require_meta(meta))
        self.systems.append(system)
        self.calls += 1
        self.seen.append((heading, text))
        return ClassifyResult(label=self._labels.get(heading, SectionType.OTHER.value))
