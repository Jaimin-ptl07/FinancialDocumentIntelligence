"""The #61 measurement runner: what it asks for, and what it refuses."""

import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import measure_extraction as m  # noqa: E402

from fdi.modules.extraction.domain.extractor import group_fields_by_unit  # noqa: E402
from fdi.modules.extraction.domain.schema.hashing import (  # noqa: E402
    definition_hash,
    to_field_spec,
)
from fdi.modules.extraction.domain.schema.parsing import (  # noqa: E402
    field_from_mapping,
    field_to_mapping,
    group_from_mapping,
    group_to_mapping,
)
from fdi.modules.extraction.domain.schema.standard import compile_standard_schema  # noqa: E402
from fdi.modules.extraction.schemas import DraftReplace, ExtractionIn  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
STANDARD = compile_standard_schema(json.loads(
    (ROOT / "docs/architecture/field-extraction-schema.v4_3.json").read_text(encoding="utf-8")))
VERSION = {
    "version": 2, "review_threshold": 0.5,
    "fields": [field_to_mapping(f) for f in STANDARD.fields],
    "groups": [group_to_mapping(g) for g in STANDARD.groups],
}


def _ground_truth(prefix: str) -> set[str]:
    return {tag for p in (ROOT / "docs/groundtruth").glob(f"{prefix}*.json")
            for tag in json.loads(p.read_text(encoding="utf-8"))["values"]}


@pytest.mark.parametrize(("name", "truth", "calls"), [
    ("remc", "REMC-", 1),
    ("tcs-standalone", "TCS-FY2025-26-standalone", 1),
    ("ril-consolidated", "RIL-", 1),
    ("tcs-consolidated", "TCS-FY2025-26-consolidated", 4),
])
def test_a_target_covers_its_ground_truth_in_as_few_calls_as_it_can(name, truth, calls):
    body = ExtractionIn.model_validate(m.request_body(m.TARGETS[name], "s", VERSION))
    chosen = [f for f in STANDARD.fields if f.field_id in set(body.field_ids or [])]
    assert _ground_truth(truth) <= {f.tag for f in chosen}
    groups = {g.key: g for g in STANDARD.groups}
    specs = [to_field_spec(f, groups[f.group]) for f in chosen if f.origin != "derived"]
    assert len(group_fields_by_unit(specs)) == calls
    assert body.use_draft == m.TARGETS[name].consolidated


def test_the_consolidated_draft_changes_the_basis_and_nothing_else():
    draft = DraftReplace.model_validate(m.consolidated_draft(VERSION, 3))
    assert draft.revision == 3
    assert {g.basis_preference for g in draft.groups} == {"consolidated"}
    before = {g.key: g for g in STANDARD.groups}
    after = {g.key: group_from_mapping(g.model_dump(), where="g") for g in draft.groups}
    for f, sent in zip(STANDARD.fields, draft.fields, strict=True):
        kept = field_from_mapping(sent.model_dump(exclude_unset=True), field_id=f.field_id)
        assert kept == f
        # So no stored standalone read can ever answer for it.
        assert definition_hash(kept, after[f.group]) != definition_hash(f, before[f.group])


def test_a_label_makes_the_draft_read_again_without_changing_what_the_model_sees():
    groups = {g.key: g for g in STANDARD.groups}
    sent = m.consolidated_draft(VERSION, 1, "again")["fields"]
    for f, body in zip(STANDARD.fields, sent, strict=True):
        labelled = field_from_mapping(body, field_id=f.field_id)
        assert definition_hash(labelled, groups[f.group]) != definition_hash(f, groups[f.group])
        if f.origin != "derived":
            assert to_field_spec(labelled, groups[f.group]) == to_field_spec(f, groups[f.group])


def test_a_plan_that_reuses_a_stored_read_is_refused_unless_allowed():
    plan = {"cells": [{"action": "reuse"}, {"action": "extract"}, {"action": "derive"}]}
    with pytest.raises(m.Refused, match="1 Field"):
        m.check_cached(plan, allow=False)
    m.check_cached(plan, allow=True)
    m.check_cached({"cells": [{"action": "extract"}]}, allow=False)


def _api(posted: list[tuple[str, dict]], *, review: object = None, status: str = "succeeded"):
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST":
            posted.append((path, json.loads(request.content)))
        answers: dict[str, object] = {
            "/api/v1/extraction-schemas": {"schemas": [
                {"id": "std", "is_standard": True, "owned_by_me": False, "name": "std"}]},
            "/api/v1/extraction-schemas/std/versions/latest": VERSION,
            f"/api/v1/reports/{m.REMC}/extracted-values": {"rows": [
                {"values": [{"field_id": "f", "review": review}]}]},
            "/api/v1/extractions/plan": {
                "to_extract": 1, "summary": {}, "model_calls": 2, "max_model_calls": 6,
                "cells": [{"action": "extract", "doc_id": m.REMC, "field_id": "f"}]},
            "/api/v1/extractions": {"run_id": "r", "job_id": "j"},
            "/api/v1/extractions/r": {"id": "r", "status": status, "counts": {}, "error": None},
            "/jobs/j/usage": {"total_cost_inr": 1.0, "call_count": 3, "input_tokens": 10,
                              "output_tokens": 5},
            "/api/v1/extractions/r/results": {"rows": [{"doc_id": m.REMC, "values": [
                {"field_id": "f", "status": "extracted", "value_as_read": 1, "error": None,
                 "provenance": {"call_round": 2}}]}]},
            f"/api/v1/extractions/r/reports/{m.REMC}/record": {"fields": []},
        }
        return httpx.Response(200, json=answers[path])

    return httpx.AsyncClient(base_url="http://t", transport=httpx.MockTransport(handle))


async def test_a_run_saves_its_record_results_and_usage(tmp_path):
    posted: list[tuple[str, dict]] = []
    async with _api(posted) as client:
        await m.run_target(client, "remc", tmp_path, force=True, allow_cached=False,
                           wait_seconds=5)
    assert {p.name for p in tmp_path.iterdir()} == {
        f"remc.{k}.json" for k in ("accepted", "plan", "run", "usage", "results", "record",
                                   "calls")}
    planned, started = (body for path, body in posted)
    assert planned == started
    assert len(started["force_field_ids"]) == 194


def test_the_call_summary_says_which_round_settled_what():
    def value(field: str, status: str, read: object, **source: int) -> dict:
        return {"field_id": field, "status": status, "value_as_read": read,
                "error": "left out" if status == "failed" else None, "provenance": source}

    cells = [{"doc_id": "d", "field_id": f, "action": "extract"} for f in "abcd"]
    plan = {"model_calls": 2, "max_model_calls": 6,
            "cells": [*cells, {"doc_id": "d", "field_id": "old", "action": "reuse"}]}
    usage = {"call_count": 4, "input_tokens": 9, "output_tokens": 3, "total_cost_inr": 1.5}
    summary = m.call_summary(plan, usage, {"rows": [{"doc_id": "d", "values": [
        value("a", "extracted", 1, call_round=1), value("b", "not_found", None, call_round=1),
        value("c", "needs_review", 0, call_round=2), value("d", "failed", None, call_round=3),
        value("old", "extracted", 5, call_round=9)]}]})
    assert summary["settled_by_round"] == {"1": {"value": 1, "null": 1},
                                           "2": {"value": 1, "null": 0}}
    assert (summary["calls"], summary["calls_planned"], summary["rounds"]) == (4, 2, 3)
    assert summary["unanswered"] == 1
    assert summary["failed"] == [{"field_id": "d", "error": "left out"}]


async def test_forcing_a_reviewed_value_is_refused_before_anything_is_queued(tmp_path):
    posted: list[tuple[str, dict]] = []
    async with _api(posted, review={"action": "corrected"}) as client:
        with pytest.raises(m.Refused, match="reviewed"):
            await m.run_target(client, "remc", tmp_path, force=True, allow_cached=False,
                               wait_seconds=5)
    assert posted == []


async def test_waiting_for_a_run_is_bounded_and_keeps_its_id(tmp_path):
    async with _api([], status="running") as client:
        with pytest.raises(m.Refused, match="still running"):
            await m.run_target(client, "remc", tmp_path, force=False, allow_cached=False,
                               wait_seconds=0)
    assert json.loads((tmp_path / "remc.accepted.json").read_text())["run_id"] == "r"
