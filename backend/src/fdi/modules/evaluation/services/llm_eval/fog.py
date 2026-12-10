"""The FOG eval: the `fog_mapping` stage body on both sides."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import cast

from fdi.modules.documents import DocumentRepository, RegistryRepository, StageContext
from fdi.modules.documents.domain.keys import artifact_key, derived_input_hash
from fdi.modules.evaluation.domain.scoring import (
    GroundTruth,
    facts_from_fog,
    parse_groundtruth,
    score_document,
)
from fdi.modules.evaluation.repositories.llm_eval_reads import usage_of_api_job
from fdi.modules.evaluation.services.llm_eval.common import (
    EVAL_KEY_PREFIX,
    FOG_STAGE,
    NEVER_EXERCISED,
    SIDES,
    EvalFailed,
    EvalServices,
    Side,
    _Eval,
    _SideResult,
)
from fdi.modules.evaluation.services.llm_eval.s1 import _require_exercised
from fdi.modules.evaluation.services.llm_eval.start import groundtruth_dir
from fdi.modules.extraction import load_schema
from fdi.modules.llmops import PinnedVersions
from fdi.modules.llmops.domain.gate import (
    EvalSide,
    KindScores,
)
from fdi.modules.usage import (
    DailySpendExceeded,
    admit_spend,
)
from fdi.observability import tracing
from fdi.shared.llm.usage import EVAL_SOURCE_PREFIX, UsageAccumulator

# --- FOG -------------------------------------------------------------------


def _groundtruth(directory: Path) -> list[GroundTruth]:
    out = []
    for path in sorted(directory.glob("*.json")):
        gt = parse_groundtruth(json.loads(path.read_text(encoding="utf-8")))
        if gt is not None:
            out.append(gt)
    return out


async def _run_fog(services: EvalServices, ev: _Eval
                   ) -> tuple[_SideResult, _SideResult, dict[str, object]]:
    if services.extractor is None:
        raise EvalFailed("the FOG-mapping eval needs the extractor client (FDI_GPT_*)")
    schema = services.schema
    if schema is None:
        schema, _source = await load_schema(store=services.store,
                                            seed_path=services.extraction_schema_path)
    truths = _groundtruth(groundtruth_dir(services.benchmark_dir))
    # The mapping calls are the admin's spend, as the S1 runs are: refused
    # up front once their daily cap is spent (the S1 runs are admitted at
    # submit, by AgentRunService).
    async with services.session_factory() as s:
        try:
            await admit_spend(s, ev.owner, services.spend_cap)
        except DailySpendExceeded as exc:
            raise EvalFailed(f"the admin's daily spend cap is reached: {exc}") from exc
        finally:
            await s.rollback()
    per_kind: dict[Side, dict[str, KindScores]] = {"live": {}, "draft": {}}
    items: dict[Side, dict[str, bool]] = {"live": {}, "draft": {}}
    keys: dict[Side, dict[str, str]] = {"live": {}, "draft": {}}
    trace_ids: dict[str, dict[str, str | None]] = {}
    for issuer in (str(i) for i in cast(list[object], ev.plan.get("items") or [])):
        ev.check_lease()
        ev.check_deadline()
        gts = [g for g in truths if g.issuer == issuer]
        if not gts:
            raise EvalFailed(f"no ground truth for {issuer}")
        doc_id, fog, fog_hash = await _fog_objects(services, issuer)
        trace_ids[issuer] = {}
        for side, pin in (("live", ev.live), ("draft", ev.draft_pin)):
            side = cast(Side, side)
            body, key, trace_id = await _map(services, ev, side, pin, doc_id, fog, fog_hash,
                                             schema)
            keys[side][issuer], trace_ids[issuer][side] = key, trace_id
            matched = _score_fog(issuer, gts, fog, body)
            items[side].update(matched)
            hits = sum(matched.values())
            per_kind[side][issuer] = KindScores(hits / len(matched) if matched else 0.0,
                                                1.0, 1.0)
    results = {}
    for side in SIDES:
        detail: dict[str, object] = {
            "per_kind": {k: {"accuracy": v.accuracy, "citation_validity": 1.0,
                             "completion_rate": 1.0} for k, v in per_kind[side].items()},
            "items": items[side], "artifact_keys": keys[side]}
        results[side] = _SideResult(EvalSide(per_kind[side], items[side]), detail)
    # C1(b) for FOG: a pin carrying the draft proves nothing -- the stage
    # body calls the model only for rows the free tiers (memory, lexical)
    # leave, and not at all when none are left or no candidate is. So, as
    # for S1, the ledger must show a call the draft side made with the
    # draft: rows of this eval's job (`_flush_usage`), at the draft's
    # version.
    if ev.api_job_id is None:
        raise EvalFailed(NEVER_EXERCISED)
    await _require_exercised(services, ev, usage_of_api_job(ev.api_job_id))
    return results["live"], results["draft"], {"trace_ids": trace_ids}


async def _fog_objects(services: EvalServices, issuer: str
                       ) -> tuple[str, Mapping[str, object], str]:
    """(doc id, its `fog_objects` body, that body's output hash) for the
    latest version of the issuer's Report -- read only."""
    doc_key = services.fog_reports.get(issuer)
    if doc_key is None:
        raise EvalFailed(f"no Report is named for ground-truth issuer {issuer}")
    async with services.session_factory() as s:
        versions = await DocumentRepository(s).list_by_doc_key(doc_key)
        if not versions:
            raise EvalFailed(f"the {issuer} Report ({doc_key}) is not in FDI")
        doc_id = versions[-1].id
        run = await RegistryRepository(s).latest_completed_run(doc_id, "fog_objects")
        key, output_hash = (run.artifact_key, run.output_hash) if run else (None, None)
        await s.rollback()
    if key is None:
        raise EvalFailed(f"the {issuer} Report ({doc_key}) has no fog_objects artifact")
    fog = await services.store.get_json(key)
    if not isinstance(fog, Mapping):
        raise EvalFailed(f"the {issuer} fog_objects artifact is not an object")
    return doc_id, fog, output_hash or ""


async def _map(services: EvalServices, ev: _Eval, side: Side, pin: PinnedVersions,
               doc_id: str, fog: Mapping[str, object], fog_hash: str,
               schema: Mapping[str, object]) -> tuple[Mapping[str, object], str, str | None]:
    """The `fog_mapping` stage body on `pin`, stored under an eval-only key
    (`eval/<eval id>/<side>/artifacts/...`); its calls billed to the ledger
    as `eval_fog_mapping`, owned by the eval's admin, with no stage run."""
    # Imported here: importing the module registers the stage in the global
    # REGISTRY, which merely importing `jobs` must not do.
    from fdi.modules.facts import FogMappingStage

    stage = FogMappingStage()
    usage = UsageAccumulator()
    svcs: dict[str, object] = {"schema": schema, "extractor": services.extractor,
                               "usage": usage, "llm_pinned": pin}

    async def read(d: str, upstream: str) -> object:
        if d == doc_id and upstream == "fog_objects":
            return fog
        raise ValueError(f"the FOG-mapping eval reads only {doc_id}'s fog_objects")

    with tracing.bind(correlation_id=ev.id, doc_id=doc_id), tracing.span(
            "llm_eval.item", {"fdi.eval_item": doc_id, "fdi.draft": side == "draft",
                              "fdi.stage": FOG_STAGE},
            parent=tracing.root_context()) as span:
        trace_id, _ = tracing.span_ids(span)
        try:
            body = await stage.run(StageContext(doc_id=doc_id, read_artifact=read,
                                                services=MappingProxyType(svcs)))
        finally:
            await _flush_usage(services, ev, usage, doc_id)
    material = stage.key_material(svcs)
    input_hash = derived_input_hash([fog_hash, material]) if material \
        else derived_input_hash([fog_hash])
    key = (f"{EVAL_KEY_PREFIX}{ev.id}/{side}/"
           + artifact_key(doc_id, FOG_STAGE, stage.version, input_hash))
    await services.store.put_json(key, body)
    if not isinstance(body, Mapping):
        raise EvalFailed(f"fog_mapping returned {type(body).__name__}, not an object")
    return body, key, trace_id


async def _flush_usage(services: EvalServices, ev: _Eval, usage: UsageAccumulator,
                       doc_id: str) -> None:
    if not usage.llm_calls:
        return
    async with services.session_factory() as s:
        repo = RegistryRepository(s)
        for call in usage.llm_calls:
            await repo.record_llm_call(
                str(uuid.uuid4()), usage=call.usage, meta=call.meta,
                source=f"{EVAL_SOURCE_PREFIX}{call.source}", doc_id=doc_id,
                correlation_id=ev.id, api_job_id=ev.api_job_id, user_id=ev.owner,
                error_kind=call.error_kind)
        await s.commit()


def _score_fog(issuer: str, gts: Sequence[GroundTruth], fog: Mapping[str, object],
               mapping: Mapping[str, object]) -> dict[str, bool]:
    """Ground-truth value id (`<issuer>:<basis>:<statement>:<tag>`) -> matched,
    for one side's mapping: the Report's line items (values) joined with the
    mapping's MAPS_TO edges, scored one value at a time by `score_document`."""
    out: dict[str, bool] = {}
    for gt in gts:
        produced = facts_from_fog(_merged(fog, mapping, gt.basis), basis=gt.basis)
        for tag, value in gt.values.items():
            one = GroundTruth(issuer=gt.issuer, fiscal_year=gt.fiscal_year, basis=gt.basis,
                              statement=gt.statement, values={tag: value}, not_reported=())
            out[f"{issuer}:{gt.basis}:{gt.statement}:{tag}"] = \
                score_document(one, produced).correct == 1
    return out


def _region(body: Mapping[str, object], basis: str) -> Mapping[str, object]:
    bases = body.get("bases")
    region = bases.get(basis) if isinstance(bases, Mapping) else None
    return region if isinstance(region, Mapping) else {}


def _merged(fog: Mapping[str, object], mapping: Mapping[str, object],
            basis: str) -> dict[str, object]:
    return {"bases": {basis: {"line_items": _region(fog, basis).get("line_items") or [],
                              "edges": _region(mapping, basis).get("edges") or []}}}
