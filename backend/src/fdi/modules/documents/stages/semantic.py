"""SemanticStage: a DERIVED stage that classifies each AST section into a
SectionType via an injected SemanticClient. Auto-chains off AstStage via
`deps=("ast",)`.

Content-addressed on `derived_input_hash([ast.output_hash])` +
`SemanticStage.version` -- deliberate, since the LLM is non-deterministic: a
second run against the same `ast` artifact is a store cache hit that does NOT
call the client again (proven in tests/integration/test_semantic_stage.py with
a call-counting fake). Each real classify() call reports its LlmCallUsage to
ctx.services["usage"] (costing feature, docs/superpowers/specs/2026-07-28-
costing-feature-design.md) -- run_stage persists these as llm_usage_event
rows after this stage returns, so a cache hit (this method never runs) does
not bill again either. The pinned prompt and model config (registry R2,
`services["llm_pinned"]`) join the key only once they differ from the seed.

A single section's classify() call can fail against a real provider without
the whole document being unclassifiable -- observed in production as Azure
OpenAI content-filter rejections (400 content_filter) on ordinary annual-
report sections (POSH/safety-incident/geopolitical-risk paragraphs are
common false-positive triggers), which the SDK raises as an exception, not
a normal response. On a large filing (1000+ sections) failing the entire
stage over one flagged paragraph is disproportionate and blocks every
downstream stage. Each section's classify() call is therefore guarded
individually: a failure degrades THAT section to SectionType.OTHER and logs
a warning, matching the "never crash the whole job over one bad input"
posture fdi.modules.extraction.domain.extractor already uses throughout. No response means no
usage to bill (costing spec decision 4) -- a guarded failure records
nothing, exactly like a request that errored before any response arrived.

That degradation is bounded (#58). run_stage caches by artifact key alone, so
an artifact built while the provider was DOWN (auth, quota, network, a wrong
deployment) labels every section OTHER permanently -- three real Reports sat at
100% OTHER for months that way. A healthy run fails zero calls; content-filter
false positives are a handful per filing. So the stage tolerates at most
`max(1, 5% of sections)` failures and never a run where EVERY call failed;
past that it raises SemanticClassificationError, run_stage stores no artifact
and marks the run failed, and a re-dispatch recomputes. It raises as soon as
the tolerance is exceeded rather than calling a dead provider for every
remaining section. Within tolerance the artifact records `failed_sections` so
the degradation stays visible."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, cast

import structlog

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.documents.domain.semantic import (
    CLASSIFY_PROMPT,
    ClassifyResult,
    SectionType,
    build_snippet,
)
from fdi.modules.documents.pipeline.registry import REGISTRY
from fdi.modules.documents.pipeline.stage import StageContext
from fdi.modules.documents.ports.semantic import SemanticClient
from fdi.shared.llm.call import Operation
from fdi.shared.llm.usage import UsageAccumulator

if TYPE_CHECKING:
    from fdi.modules.llmops import PinnedVersions

log = structlog.get_logger(__name__)

# The share of sections whose classify() may fail before the run is treated as
# an outage rather than a few rejected paragraphs. See the module docstring.
MAX_FAILED_FRACTION = 0.05


class SemanticClassificationError(RuntimeError):
    """Too many classify() calls failed for the artifact to be trusted."""


def failure_tolerance(section_count: int) -> int:
    """How many failed sections a run of `section_count` may absorb: 5%,
    floored at one so a single rejected paragraph never blocks a short report.
    (A run where every call failed is refused separately, whatever this says.)"""
    return max(1, int(section_count * MAX_FAILED_FRACTION))


class SemanticStage:
    name = "semantic"
    version = 2  # v2: the body records `failed_sections` (#58)
    deps: tuple[str, ...] = ("ast",)

    async def run(self, ctx: StageContext) -> object:
        ast = cast(Mapping[str, object], await ctx.read("ast"))
        client = cast(SemanticClient, ctx.services["semantic"])
        usage = cast(UsageAccumulator, ctx.services["usage"])
        # The versions run_stage pinned for this run (registry R2); none
        # (no registry wired) is the in-code prompt and the client's own model.
        pinned = cast("PinnedVersions | None", ctx.services.get("llm_pinned"))
        prompt = pinned.prompt_or(CLASSIFY_PROMPT) if pinned is not None else CLASSIFY_PROMPT
        model = pinned.model(Operation.SEMANTIC_CLASSIFY) if pinned is not None else None

        sections_out: list[dict[str, object]] = []
        sections_raw = ast.get("sections")
        sections = (
            [s for s in sections_raw if isinstance(s, dict)]
            if isinstance(sections_raw, list)
            else []
        )
        tolerance = failure_tolerance(len(sections))
        failed = 0
        cause: Exception | None = None
        for section in sections:
            heading_raw = section.get("heading")
            heading = heading_raw if isinstance(heading_raw, str) else ""
            paragraphs_raw = section.get("paragraphs")
            paragraphs = (
                [p for p in paragraphs_raw if isinstance(p, str)]
                if isinstance(paragraphs_raw, list)
                else []
            )
            snippet = build_snippet(paragraphs)
            meta = prompt.meta(Operation.SEMANTIC_CLASSIFY, model=model)
            try:
                result = client.classify(heading, snippet, meta=meta, system=prompt.text)
            except Exception as exc:
                if isinstance(exc, ModelCallFailed):
                    usage.record_failed("semantic_classify", exc.usage(), meta=meta,
                                        error_kind=exc.reason)
                log.warning(
                    "semantic.classify_failed", doc_id=ctx.doc_id,
                    heading=heading, error=repr(exc),
                )
                failed += 1
                # What may pass decides over a refusal: the step is then tried again.
                if isinstance(exc, ModelCallFailed) or not isinstance(cause, ModelCallFailed):
                    cause = exc
                if failed > tolerance:
                    raise SemanticClassificationError(
                        f"{failed} of {len(sections)} sections failed to "
                        f"classify (tolerance {tolerance}); last error: {exc!r}"
                    ) from cause
                result = ClassifyResult(label=SectionType.OTHER.value)
            if result.usage is not None:
                usage.record_llm("semantic_classify", result.usage, meta=meta)
            section_type = SectionType(result.label)
            sections_out.append(
                {
                    "heading": heading_raw,
                    "type": section_type.value,
                    "paragraph_count": len(paragraphs),
                }
            )

        if sections and failed == len(sections):
            raise SemanticClassificationError(
                f"all {failed} sections failed to classify"
            ) from cause
        return {
            "schema_version": 2,
            "sections": sections_out,
            "failed_sections": failed,
        }

    def key_material(self, services: Mapping[str, object]) -> str:
        """The pinned prompt and model, once they differ from the seed (spec
        sec 5.3): a new live version re-keys the artifact, while the seeded
        versions keep today's key byte-identical ("" adds nothing)."""
        pinned = cast("PinnedVersions | None", services.get("llm_pinned"))
        if pinned is None:
            return ""
        return pinned.off_seed_material(CLASSIFY_PROMPT, Operation.SEMANTIC_CLASSIFY)


REGISTRY.register(SemanticStage())
