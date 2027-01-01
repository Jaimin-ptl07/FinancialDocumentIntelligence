"""SemanticStage: a DERIVED stage that classifies each AST section into a
SectionType via an injected SemanticClient. Auto-chains off AstStage via
`deps=("ast",)`.

Content-addressed on `derived_input_hash([ast.output_hash])` +
`SemanticStage.version` -- deliberate, since the LLM is non-deterministic: a
second run against the same `ast` artifact is a store cache hit that does NOT
call the client again (proven in tests/integration/test_semantic_stage.py with
a call-counting fake). The pinned prompt and model config (registry R2,
`services["llm_pinned"]`) join the key only once they differ from the seed.

Each call goes through `services["paid_calls"]` (E2 spec §6.1), which saves the
answer with its usage and cost as it arrives: another attempt asks only for the
sections that have none. Without one (`run_stage`), the usage is reported to
`services["usage"]` and recorded when the stage returns.

A section whose call fails does not fail the whole Report. Azure's content filter
refuses ordinary paragraphs (POSH, safety incidents, geopolitical risk), and a
filing has up to 1000+ sections. Such a section is labelled OTHER and named in the
result's `gaps`. One that fails for now is tried again in the step's next attempt,
and is a gap only after the last; three in a row are an outage, which never is
(`CallTally`). If nothing was answered after a failure, one more short question tells
whether the service is there.

That degradation is bounded (#58): a run that labelled every section OTHER because
the provider was down used to be stored for good. At most `max(1, 5% of sections)`
may fail, and never all of them; past that the stage raises and nothing is stored."""

from collections.abc import Mapping
from functools import partial
from typing import TYPE_CHECKING, Final, cast

import structlog

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.documents.domain.semantic import (
    CHECK_HEADING,
    CLASSIFY_PROMPT,
    ClassifyResult,
    SectionType,
    build_snippet,
)
from fdi.modules.documents.pipeline.failures import FailureKind, classify
from fdi.modules.documents.pipeline.registry import REGISTRY
from fdi.modules.documents.pipeline.stage import StageContext
from fdi.modules.documents.ports.semantic import SemanticClient
from fdi.shared.llm.call import Operation
from fdi.shared.llm.paid import CallFailed, CallsFailed, CallTally, DirectCalls, PaidCaller
from fdi.shared.llm.usage import UsageAccumulator

if TYPE_CHECKING:
    from fdi.modules.llmops import PinnedVersions

log = structlog.get_logger(__name__)

# The share of sections whose classify() may fail before the run is treated as
# an outage rather than a few rejected paragraphs. See the module docstring.
MAX_FAILED_FRACTION = 0.05

# Failures that may be over by the next attempt.
_TEMPORARY: Final = frozenset({
    FailureKind.RATE_LIMITED, FailureKind.UNAVAILABLE, FailureKind.RESOURCE})


class SemanticClassificationError(RuntimeError):
    """Too many classify() calls failed for the artifact to be trusted."""


def failure_tolerance(section_count: int) -> int:
    """How many failed sections a run of `section_count` may absorb: 5%,
    floored at one so a single rejected paragraph never blocks a short report.
    (A run where every call failed is refused separately, whatever this says.)"""
    return max(1, int(section_count * MAX_FAILED_FRACTION))


class NotALabel(ValueError):
    """The model replied with something else. Without the reply: it is not logged."""


def _section_type(label: object) -> SectionType:
    try:
        return SectionType(cast(str, label))
    except ValueError:
        raise NotALabel("the reply is not a section label") from None


def _load(saved: object) -> ClassifyResult:
    """A saved reply, also one that is no label: asking again would be paid for again."""
    label = cast("Mapping[str, object]", saved)["label"]
    if not isinstance(label, str):
        raise TypeError("not a saved label")
    return ClassifyResult(label=label)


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
        paid = cast("PaidCaller", ctx.services.get("paid_calls") or DirectCalls(usage))
        tally = CallTally()

        def ask(heading: str, snippet: str) -> ClassifyResult:
            result = client.classify(heading, snippet, meta=meta, system=prompt.text)
            tally.succeeded()
            return result

        def record_failed(exc: Exception) -> None:
            if isinstance(exc, ModelCallFailed):
                usage.record_failed("semantic_classify", exc.usage(), meta=meta,
                                    error_kind=exc.reason)

        def settle_doubt() -> None:
            """A section may be at fault, or the service may have gone away: the others may
            all have been answered before this attempt. Raises if it is the service."""
            if not (tally.in_doubt and paid.tells_outages):
                return
            try:
                paid.sign_of_life(source="semantic_classify", meta=meta,
                                  fn=partial(ask, CHECK_HEADING, ""), usage_of=lambda r: r.usage)
            except CallFailed as failure:
                record_failed(failure.error)
                if classify(failure.error, self.name).kind is not FailureKind.REFUSED:
                    raise CallsFailed("no call was answered after one failed") from tally.cause

        meta = prompt.meta(Operation.SEMANTIC_CLASSIFY, model=model)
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
            try:
                result = paid.call(
                    source="semantic_classify", meta=meta,
                    request={"heading": heading, "snippet": snippet},
                    fn=partial(ask, heading, snippet), usage_of=lambda r: r.usage,
                    dump=lambda r: {"label": r.label}, load=_load)
                section_type = _section_type(result.label)
            except (CallFailed, NotALabel) as failure:
                exc = failure.error if isinstance(failure, CallFailed) else failure
                record_failed(exc)
                log.warning(
                    "semantic.classify_failed", doc_id=ctx.doc_id,
                    heading=heading, error=repr(exc),
                )
                kind = classify(exc, self.name).kind
                try:
                    tally.failed(heading, temporary=kind in _TEMPORARY,
                                 refused=kind is FailureKind.REFUSED,
                                 of_service=kind is not FailureKind.RESOURCE,
                                 last=paid.is_last_attempt(kind), error=exc)
                except CallsFailed:
                    # Saved answers may lie between them: then each may be at fault itself.
                    settle_doubt()
                    raise
                if tally.count > tolerance:
                    settle_doubt()
                    raise SemanticClassificationError(
                        f"{tally.count} of {len(sections)} sections failed to "
                        f"classify (tolerance {tolerance}); last error: {exc!r}"
                    ) from tally.cause
                section_type = SectionType.OTHER
            sections_out.append(
                {
                    "heading": heading_raw,
                    "type": section_type.value,
                    "paragraph_count": len(paragraphs),
                }
            )

        settle_doubt()
        if sections and tally.count == len(sections):
            raise SemanticClassificationError(
                f"all {tally.count} sections failed to classify"
            ) from tally.cause
        gaps = tally.gaps()
        body: dict[str, object] = {
            "schema_version": 2,
            "sections": sections_out,
            "failed_sections": len(gaps),
        }
        # Only then: a result without failures keeps the form, and the hash, it always had.
        return body | {"gaps": {"sections": gaps}} if gaps else body

    def gaps(self, body: object) -> Mapping[str, object] | None:
        """The headings of the sections without a label of their own. A result from before
        these were named only says how many."""
        result = cast("Mapping[str, object]", body)
        if not result.get("failed_sections"):
            return None
        return cast("Mapping[str, object]", result.get("gaps") or {
            "sections": [], "unnamed": result["failed_sections"]})

    def key_material(self, services: Mapping[str, object]) -> str:
        """The pinned prompt and model, once they differ from the seed (spec
        sec 5.3): a new live version re-keys the artifact, while the seeded
        versions keep today's key byte-identical ("" adds nothing)."""
        pinned = cast("PinnedVersions | None", services.get("llm_pinned"))
        if pinned is None:
            return ""
        return pinned.off_seed_material(CLASSIFY_PROMPT, Operation.SEMANTIC_CLASSIFY)


REGISTRY.register(SemanticStage())
