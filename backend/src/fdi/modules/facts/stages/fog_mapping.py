"""FogMappingStage: the ONLY billed stage in the pipeline.

Isolating the model here is most of the operational value of moving to stages.
A validation-rule change, a new ratio, a confidence re-tune or a taxonomy edit
re-runs `fog_reason` at zero marginal cost; under the old synchronous route
every one of those re-paid for the whole document.

Three tiers, cheapest first: memory (free, deterministic) -> lexical (free) ->
one LLM call per unit for whatever is left. A unit whose free tiers settle
everything is never sent, so a second run with warm memory can cost nothing.

Each call goes through `services["paid_calls"]` (E2 spec §6.1), as in `semantic`: the reply
is saved with its usage and cost as it arrives, before anything is made of it, so no other
attempt pays for it again, also when it turns out to be of no use. Without one (an
evaluation), the usage is reported to `services["usage"]`.

A call that fails never makes up an answer. The lines it was about stay `unmapped`, with the
reason `model_call_failed`, and the other groups keep their Concepts. If it may be over by the
next attempt the step fails, and that attempt asks only for what is missing. What is refused,
or still fails at the last attempt, is a gap: the result names the group, and a Retry asks for
it again. An outage never is a gap: `FailedCalls` tells the two apart. There is no limit to
the gaps, unlike in `semantic`: most lines need no model. Only if every call failed by a fault
of our own does the step fail, as its gaps would hide that.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

import structlog

from fdi.modules.documents import REGISTRY, FailedCalls, StageContext
from fdi.modules.facts.domain.fog.concepts import (
    MAX_CANDIDATES,
    ConceptCandidate,
    all_concepts,
    build_concept_index,
)
from fdi.modules.facts.domain.fog.mapping import (
    CHECK_QUESTION,
    MAP_PROMPT,
    MapUnit,
    Resolution,
    build_map_prompt,
    combined_rows,
    mapping_edges,
    read_map_reply,
    resolve_from_memory,
    resolve_lexical,
    row_ids,
    units_from_fog,
    unmapped_labels,
)
from fdi.modules.facts.domain.fog.memory import MemoryStore
from fdi.modules.facts.stages.taxonomy import needed_taxonomy
from fdi.shared.hashing import sha256_hex
from fdi.shared.llm.call import ModelChoice, Operation, Prompt
from fdi.shared.llm.paid import CallFailed, CallsFailed, DirectCalls, PaidCaller
from fdi.shared.llm.pricing import LlmCallUsage
from fdi.shared.llm.usage import UsageAccumulator
from fdi.shared.serialization import canonical_json_bytes

if TYPE_CHECKING:
    from fdi.modules.llmops import PinnedVersions

log = structlog.get_logger(__name__)

STAGE_NAME: Final = "fog_mapping"


def _note_candidates(schema: Mapping[str, object]) -> tuple[ConceptCandidate, ...]:
    """Every tagged concept -- note rows are DETAIL and match descendants."""
    index = build_concept_index(schema)
    seen: dict[str, ConceptCandidate] = {}
    for group in index.groups:
        for candidate in group.candidates:
            seen.setdefault(candidate.tag, candidate)
    return tuple(seen.values()) or all_concepts(schema)


@dataclass(frozen=True)
class _Reply:
    """What the model said about a unit, as it came. `billed`: it was told what it cost."""

    data: object
    usage: LlmCallUsage | None
    billed: bool


def _load(saved: object) -> _Reply:
    answer = cast("Mapping[str, object]", saved)
    return _Reply(answer["reply"], None, bool(answer["billed"]))


class _Questions:
    """The model calls of one run of the step."""

    def __init__(
        self, client: object, *, paid: PaidCaller, usage: UsageAccumulator, prompt: Prompt,
        model: ModelChoice | None,
    ) -> None:
        self._client, self._paid, self._asked = client, paid, 0
        self._system = prompt.text
        self._meta = prompt.meta(Operation.FOG_MAPPING, model=model)
        self._failed = FailedCalls[dict[str, str]](
            STAGE_NAME, source=STAGE_NAME, meta=self._meta, paid=paid, usage=usage,
            check=lambda: self._send(CHECK_QUESTION).usage)

    def ask(self, unit: MapUnit, user: str) -> _Reply | None:
        """The model's reply, or None if the call failed. Raises `CallsFailed` in an outage."""
        def send() -> _Reply:
            reply = self._send(user)
            self._failed.answered()
            return reply

        self._asked += 1
        try:
            return self._paid.call(
                source=STAGE_NAME, meta=self._meta, request={"user": user}, fn=send,
                usage_of=lambda reply: reply.usage,
                dump=lambda reply: {"reply": reply.data, "billed": reply.billed}, load=_load)
        except CallFailed as failure:
            exc = failure.error
            log.warning("fog_mapping.unit_failed", unit=unit.unit_id, error=type(exc).__name__)
            self._failed.add({"basis": unit.basis, "title": unit.title or unit.unit_id}, exc)
            return None

    def _send(self, user: str) -> _Reply:
        result = self._client.extract(  # type: ignore[attr-defined]
            system=self._system, user=user, meta=self._meta)
        return _Reply(result.data, result.usage, result.usage is not None)

    def gaps(self) -> list[dict[str, str]]:
        """The groups that stay without a reply. Raises `CallsFailed` if the service is away,
        if another attempt is to ask for some of them, or if all failed by our own fault."""
        self._failed.settle()
        if self._failed.all_our_own and self._failed.count == self._asked:
            raise CallsFailed("every call failed, and none through the service"
                              ) from self._failed.cause
        return self._failed.gaps()


def _resolve_unit(
    unit: MapUnit, *, questions: _Questions | None, store: MemoryStore | None,
) -> tuple[dict[str, Resolution], int, int, int, str]:
    """One unit through all three tiers.

    Returns (resolutions, llm_calls, llm_calls_billed, dropped, reason).
    `llm_calls` is every model call ATTEMPTED (success or failure);
    `llm_calls_billed` is the subset that returned `.usage` -- the two used
    to be conflated under one `llm_calls` count, so the artifact and
    `GET /documents/{doc_id}/cost` disagreed about how many calls were
    actually billed. `dropped` is how many candidates `build_map_prompt`
    capped out of the prompt (0 when no call was made). `reason` explains
    what happened to whatever stayed UNMAPPED. "model answered unmapped" and
    "the model call raised" previously produced byte-identical bodies AND
    diagnostics -- an honest refusal and a swallowed outage were literally
    indistinguishable, which is the failure this graph exists to prevent."""
    resolved: dict[str, Resolution] = {}
    if store is not None:
        resolved.update(resolve_from_memory(unit, store))
    for row_id, resolution in resolve_lexical(unit).items():
        resolved.setdefault(row_id, resolution)

    # `resolved` and `unmapped_labels`'s return are both keyed by
    # `row_ids(unit)` (fdi.modules.facts.domain.fog.mapping) -- the item id, not the label,
    # so two rows sharing one caption ("Lease liabilities" under both
    # Non-current and Current liabilities) are tracked as two rows here.
    residue = unmapped_labels(unit, resolved)
    if not residue:
        return resolved, 0, 0, 0, ""
    if questions is None:
        return resolved, 0, 0, 0, "no_client"

    # Carry the residual rows' ids, kinds AND sections into the follow-up
    # unit -- not just their labels. Losing any of the three here is exactly
    # how the second pass would lose the information this fix adds: without
    # ids the reply couldn't be keyed back to a row, without sections the
    # model would see "Lease liabilities" twice with nothing to tell the
    # rows apart.
    residue_keys = {row_id for row_id, _label in residue}
    row_index = {
        row_id: index for index, row_id in enumerate(row_ids(unit))
    }
    positions = sorted(
        row_index[row_id] for row_id in residue_keys if row_id in row_index
    )
    ask = MapUnit(
        unit_id=unit.unit_id, kind=unit.kind, title=unit.title,
        labels=tuple(unit.labels[i] for i in positions),
        # Tags already claimed cannot be claimed twice.
        candidates=tuple(
            c for c in unit.candidates
            if c.tag not in {r.tag for r in resolved.values()}
        ),
        kinds=tuple(
            unit.kinds[i] if i < len(unit.kinds) else "unknown"
            for i in positions
        ),
        basis=unit.basis,
        sections=tuple(
            unit.sections[i] if i < len(unit.sections) else () for i in positions
        ),
        item_ids=tuple(row_ids(unit)[i] for i in positions),
    )
    if not ask.candidates:
        return resolved, 0, 0, 0, "no_candidate_left"

    # The system half is the pinned `fog_mapping` version (registry R2), which
    # `questions` holds; MAP_PROMPT -- exactly what this returns -- without one.
    _code_system, user, dropped = build_map_prompt(ask)
    if dropped:
        log.info(
            "fog_mapping.candidates_capped", unit=unit.unit_id,
            dropped=dropped, cap=MAX_CANDIDATES,
        )
    reply = questions.ask(unit, user)
    if reply is None:
        return resolved, 1, 0, dropped, "model_call_failed"
    ask_labels = dict(zip(row_ids(ask), ask.labels, strict=True))
    for row_id, tag in read_map_reply(reply.data, ask).items():
        resolved[row_id] = Resolution(ask_labels.get(row_id, row_id), tag, "llm", 0.0)
    return resolved, 1, int(reply.billed), dropped, "model_said_unmapped"


def build_mapping(
    fog: Mapping[str, object],
    schema: Mapping[str, object],
    *,
    client: object,
    store: MemoryStore | None,
    usage: UsageAccumulator | None = None,
    paid: PaidCaller | None = None,
    prompt: Prompt = MAP_PROMPT,
    model: ModelChoice | None = None,
) -> dict[str, object]:
    """Map every basis of a FOG. Pure orchestration over the three tiers.
    `prompt` and `model` are the run's pinned versions (registry R2). Raises
    `CallsFailed` if calls failed that another attempt is to make again."""
    usage = usage if usage is not None else UsageAccumulator()
    questions = None if client is None else _Questions(
        client, paid=paid or DirectCalls(usage), usage=usage, prompt=prompt, model=model)
    face_candidates = all_concepts(schema)
    note_candidates = _note_candidates(schema)

    bases_raw = fog.get("bases") if isinstance(fog, Mapping) else None
    bases = bases_raw if isinstance(bases_raw, Mapping) else {}

    out_bases: dict[str, object] = {}
    diagnostics: dict[str, object] = {}

    for basis in sorted(bases):
        region = bases[basis]
        if not isinstance(region, Mapping):
            continue
        units = units_from_fog(
            region, face_candidates=face_candidates, note_candidates=note_candidates,
            basis=basis,
        )
        resolutions: dict[str, dict[str, Resolution]] = {}
        # The second concept a combined row states ("Basic and diluted" EPS).
        also: dict[str, dict[str, Resolution]] = {}
        # row id -> (label, why). Keyed by ROW, not by label: two rows can
        # share one caption ("Lease liabilities" under both Non-current and
        # Current liabilities), and a label key would let one row's reason
        # silently stand in for the other's -- exactly the collapse this
        # phase exists to fix.
        unmapped: dict[str, tuple[str, str]] = {}
        calls = 0
        billed_calls = 0
        dropped_candidates = 0
        for unit in units:
            resolved, made, billed, dropped, reason = _resolve_unit(
                unit, questions=questions, store=store)
            resolutions[unit.unit_id] = resolved
            also[unit.unit_id] = combined_rows(unit, resolved)
            calls += made
            billed_calls += billed
            dropped_candidates += dropped
            for row_id, label in unmapped_labels(unit, resolved):
                unmapped.setdefault(row_id, (label, reason or "no_candidate"))

        edges, proof = mapping_edges(resolutions, region, also=also)
        tally = {"memory": 0, "lexical": 0, "llm": 0}
        for record in proof:
            # `resolve_lexical` qualifies its method as "lexical:name" or
            # "lexical:alias" (fdi.modules.facts.domain.fog.mapping) -- the tier prefix, not
            # the exact string, is what diagnostics buckets on.
            method = str(record.get("method", "")).split(":", 1)[0]
            if method in tally:
                tally[method] += 1

        out_bases[basis] = {
            "edges": [
                {"type": e.type, "source": e.source, "target": e.target}
                for e in edges
            ],
            "proof": proof,
            # Sorted by (label, row id): label-first keeps the common case --
            # no two unresolved rows sharing a caption -- reading exactly as
            # before; the row id is only a tiebreaker so two genuinely
            # distinct rows with the same label never collapse into one
            # artifact entry.
            # `line_item` is EMITTED, not merely used to sort. It was a
            # tiebreaker that got dropped, which made two genuinely distinct
            # unresolved rows byte-identical in the artifact -- the exact
            # collapse the tiebreaker existed to prevent, just moved one step
            # later. MEASURED on TCS consolidated: 93 of 379 unmapped records
            # share their (label, reason) with another, and a React list keyed
            # on the label crashed on the duplicate. It also matches `proof`,
            # so an unmapped row can be located on the page like any fact.
            "unmapped": [
                {"label": label, "reason": reason, "line_item": row_id}
                for label, row_id, reason in sorted(
                    (label, row_id, reason)
                    for row_id, (label, reason) in unmapped.items()
                )
            ],
        }
        diagnostics[basis] = {
            "units": len(units),
            "labels": sum(len(u.labels) for u in units),
            "by_memory": tally["memory"],
            "by_lexical": tally["lexical"],
            "by_llm": tally["llm"],
            "unmapped": len(unmapped),
            # `llm_calls` is every question; `llm_calls_billed` is the subset
            # whose reply came with `.usage` -- a failed call is never billed.
            # A saved reply counts as it did when it arrived, so a result made
            # again from these is the same. What was paid is in the ledger.
            "llm_calls": calls,
            "llm_calls_billed": billed_calls,
            # How many candidates `build_map_prompt`'s MAX_CANDIDATES cap cut
            # out of a prompt in this basis -- 0 means nothing was capped.
            "prompt_candidates_dropped": dropped_candidates,
        }

    # A schema that yields NO concepts makes every basis map nothing, and the
    # per-basis diagnostics of that are byte-identical to an honest "this
    # document discloses nothing" -- 0 edges, 0 facts, 0 cost, no failure.
    # MEASURED: the on-disk v3.2 seed `load_schema` serves by default carries
    # ZERO `tag` keys (v4.3 carries 262), so wiring it turned the whole of
    # Domain 1 into a silent no-op. Recording the concept count is what makes
    # "the schema is wrong" distinguishable from "the report is empty".
    if not face_candidates:
        log.warning(
            "fog_mapping.schema_has_no_concepts",
            doc_id=str(fog.get("doc_id", "")) if isinstance(fog, Mapping) else "",
            hint="load_schema is serving a schema with no `tag` keys "
                 "(the v3.2 seed); the FOG requires a v4.3-shaped document",
        )

    gaps = questions.gaps() if questions is not None else []
    body: dict[str, object] = {
        # v4: `resolve_lexical` refuses a kind-mismatched candidate (a count,
        # per-share figure or ratio can never satisfy a currency concept) and
        # a match below `LEXICAL_FLOOR`, so `proof` and `unmapped` both change.
        # v5: diagnostics split `llm_calls` (attempted) from `llm_calls_billed`
        # (returned usage) and gained `prompt_candidates_dropped`; memory
        # lookups are now basis-scoped -- Task 6, the Phase 3-4 review minors.
        # v6: units now carry each label's `section_path` and `build_map_prompt`
        # renders it, so a document with two rows sharing one caption -- both
        # labelled identically -- now asks the model to distinguish them.
        # v7: every resolution table is keyed by ROW (the FOG line item id),
        # not by label -- two rows sharing one caption ("Lease liabilities"
        # under both Non-current and Current liabilities) used to collapse
        # into a single label-keyed entry, so the second overwrote the
        # first. The prompt now numbers each row and the reply is read back
        # by that number; `proof` and `unmapped` both change shape as a
        # result (still `{"label", "reason"}` per unmapped entry, but no
        # longer collapsed across rows sharing a label).
        # v8: a statement FACE's candidates are bounded by its statement
        # (cash flow vs everything else), so `proof` changes for any face
        # row a cross-statement concept used to win (#66).
        # v9: "Non Current" concept names read as non-current, a derived
        # concept's declared "as reported" twin takes its hit, and a "basic
        # and diluted" row carries a second proof record for the other EPS
        # concept (#66 follow-up).
        "schema_version": 9,
        "doc_id": str(fog.get("doc_id", "")) if isinstance(fog, Mapping) else "",
        "schema": {
            "face_concepts": len(face_candidates),
            "note_concepts": len(note_candidates),
            "usable": bool(face_candidates),
        },
        "bases": out_bases,
        "diagnostics": diagnostics,
    }
    # Only then: a result without failures keeps the form, and the hash, it always had.
    return body | {"gaps": {"line_groups": gaps}} if gaps else body


def _unnamed_gaps(body: Mapping[str, object]) -> int:
    """How many groups a result from before gaps were named lacks: those whose call failed."""
    bases = cast("Mapping[str, Mapping[str, list[Mapping[str, object]]]]", body.get("bases") or {})
    counts = cast("Mapping[str, Mapping[str, int]]", body.get("diagnostics") or {})
    return sum(
        max(1, counts.get(basis, {}).get("llm_calls", 0)
            - counts.get(basis, {}).get("llm_calls_billed", 0))
        for basis, mapped in bases.items()
        if any(line.get("reason") == "model_call_failed" for line in mapped.get("unmapped", [])))


class FogMappingStage:
    name = STAGE_NAME
    # v4: kind-mismatched and sub-floor lexical matches are now refused.
    # v5: billed-call count, prompt candidate cap, and basis-scoped memory.
    # v6: units carry each label's `section_path` and the prompt renders it.
    # v7: resolution tables are keyed by row (item id), not by label.
    # v8: the section subset must clear _SECTION_CONFIDENT to take first
    #     refusal, and a reply may only name a candidate the prompt SHOWED.
    # v9: a statement FACE drops the GROSS twin of any name a NET twin
    #     shares -- the face reports net carrying amounts.
    # v10: an unmapped record carries its `line_item`, so two rows sharing
    #      a caption stay distinct in the artifact.
    # v11: a statement FACE is bounded by its statement -- a cash-flow face
    #      maps only to cash-flow concepts and no other face maps to one
    #      (#66: the P&L's "PROFIT BEFORE TAX" had resolved to CFPBT). A
    #      token-overlap guess the excluded concepts beat or tied goes to the
    #      model rather than resolving lexically.
    # v12: "Non Current" names are non-current (TCS's current Inventories had
    #      become NCINVT), a derived concept's DECLARED "as reported" twin
    #      takes its hit (INVT over TOTINVT), and a "Basic and diluted" EPS
    #      row maps to EPSD as well as EPSB (#66 follow-up, F-FA-2).
    version = 12
    deps: tuple[str, ...] = ("fog_objects",)

    async def run(self, ctx: StageContext) -> object:
        fog = cast(Mapping[str, object], await ctx.read("fog_objects"))
        schema = needed_taxonomy(ctx)
        client = ctx.services.get("extractor")
        usage = cast(UsageAccumulator | None, ctx.services.get("usage"))
        # The versions `body_services` pinned for this run (registry R2); none
        # (no registry wired) is MAP_PROMPT and the client's own model.
        pinned = cast("PinnedVersions | None", ctx.services.get("llm_pinned"))
        prompt = pinned.prompt_or(MAP_PROMPT) if pinned is not None else MAP_PROMPT
        model = pinned.model(Operation.FOG_MAPPING) if pinned is not None else None
        return build_mapping(fog, schema, client=client, store=None, usage=usage,
                             paid=cast(PaidCaller | None, ctx.services.get("paid_calls")),
                             prompt=prompt, model=model)

    def gaps(self, body: object) -> Mapping[str, object] | None:
        """The groups of lines the model was not able to answer about. A result from before
        these were named only says how many."""
        result = cast("Mapping[str, object]", body)
        if named := result.get("gaps"):
            return cast("Mapping[str, object]", named)
        unnamed = _unnamed_gaps(result)
        return {"line_groups": [], "unnamed": unnamed} if unnamed else None

    def key_material(self, services: Mapping[str, object]) -> str:
        """The taxonomy schema's digest. Canonical JSON so dict ordering cannot
        change the key and cause a spurious re-bill of the only paid stage.

        Plus the pinned prompt and model once they differ from the seed (spec
        sec 5.3): the seeded versions add nothing, so their key is today's."""
        return "|".join(part for part in (self._schema_digest(services),
                                          self._registry_material(services)) if part)

    @staticmethod
    def _schema_digest(services: Mapping[str, object]) -> str:
        schema = services.get("schema")
        if not isinstance(schema, Mapping):
            return ""
        try:
            return sha256_hex(canonical_json_bytes(schema))
        except Exception:  # noqa: BLE001 - a key is never worth failing a run
            return ""

    @staticmethod
    def _registry_material(services: Mapping[str, object]) -> str:
        pinned = cast("PinnedVersions | None", services.get("llm_pinned"))
        if pinned is None:
            return ""
        return pinned.off_seed_material(MAP_PROMPT, Operation.FOG_MAPPING)


REGISTRY.register(FogMappingStage())
