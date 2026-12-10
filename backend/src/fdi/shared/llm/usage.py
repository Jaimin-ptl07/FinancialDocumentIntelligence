"""The per-stage-execution LLM usage collector (costing feature, docs/
superpowers/specs/2026-07-28-costing-feature-design.md sec 3.3).

A stage's `run()` only ever returns its artifact body -- widening that
return contract to also carry cost data would break the "framework owns
all I/O and persistence" principle every Stage already follows (see
fdi.modules.documents.pipeline.stage's own docstring). Instead, `run_stage` constructs ONE
UsageAccumulator per invocation, injects it into StageContext.services
under the key "usage", and a stage implementation that makes real LLM
calls (currently only SemanticStage) reports each one to it as it happens
-- purely in-memory, no I/O, safe to call from inside a stage's near-pure
`run()`. `run_stage` reads the accumulator back AFTER `stage.run()`
returns (on success OR failure) and persists one llm_usage_event row per
entry, attributing them to that execution's stage_run_id.

Each entry carries the call's `CallMeta` (LLM observability O1), and a call
the model-call policy gave up on is an entry too (`record_failed`): a
`failed` row with no tokens, its attempts and `error_kind`."""

from dataclasses import dataclass, field
from typing import Final

from fdi.shared.llm.call import CallMeta
from fdi.shared.llm.pricing import LlmCallUsage

# Registry R4: the ledger source prefix of every model call an `llm_eval`
# job's work makes (migration 0035), so eval spend is never read as product
# spend. Here, in a leaf module, so every caller that bills can reach it.
EVAL_SOURCE_PREFIX: Final = "eval_"


@dataclass(frozen=True)
class RecordedLlmCall:
    source: str
    usage: LlmCallUsage
    meta: CallMeta
    error_kind: str | None = None  # set: the call failed


@dataclass
class UsageAccumulator:
    llm_calls: list[RecordedLlmCall] = field(default_factory=list)

    def record_llm(self, source: str, usage: LlmCallUsage, *, meta: CallMeta) -> None:
        self.llm_calls.append(RecordedLlmCall(source=source, usage=usage, meta=meta))

    def record_failed(self, source: str, usage: LlmCallUsage, *, meta: CallMeta,
                      error_kind: str) -> None:
        """A call that returned nothing: `usage` is `ModelCallFailed.usage()`."""
        self.llm_calls.append(RecordedLlmCall(source=source, usage=usage, meta=meta,
                                              error_kind=error_kind))
