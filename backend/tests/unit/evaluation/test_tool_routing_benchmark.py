"""The tool-routing benchmark (docs/groundtruth/benchmark/tool-routing/) is a
small S1-format set that asks, per agent tool, two or three questions a
correct /ask run answers with that tool. These tests hold it to the tool
registry -- every tool is either targeted or recorded as unreachable -- and
its gold to the hand-keyed ground truth it reuses."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from fdi.modules.evaluation.domain.benchmark import (
    ISSUER_DOC_KEYS,
    Benchmark,
    combine_benchmarks,
    tool_alternatives,
)
from fdi.modules.research.tools.specialists import agent_registry

_GT = Path(__file__).resolve().parents[4] / "docs" / "groundtruth"
_DIR = _GT / "benchmark" / "tool-routing"
_WRITES = frozenset({"run_extraction", "add_extraction_field", "save_research_report"})
# Tools /ask cannot be asked to exercise, and why (see the set's README).
_NOT_EXERCISED = {
    # Writes: an eval question must not change FDI's data or spend Azure on an
    # extraction. They appear only as forbidden_tools on every item.
    "run_extraction": "write; extracts (Azure) and needs an Approval above its cell threshold",
    "add_extraction_field": "write; publishes a new schema version",
    "save_research_report": "write; saves a Research report (only when a report is asked for)",
    # Registered for the Reporting specialist, which never runs as a planned
    # task: the report is written after `record` by ReportWriter, which
    # offers the model no tools and reads the session itself.
    "read_research_session": "unreachable: no Reporting task is ever given tools",
}


def _files() -> list[tuple[str, dict[str, Any]]]:
    return [(p.name, json.loads(p.read_text(encoding="utf-8")))
            for p in sorted(_DIR.glob("*.json"))]


def _raw_items() -> list[dict[str, Any]]:
    return [item for _, body in _files() for item in body["items"]]


def _bench() -> Benchmark:
    return combine_benchmarks(_files(), where=str(_DIR))


def _tools_named(entries: tuple[str, ...] | None) -> set[str]:
    return {t for e in entries or () for t in tool_alternatives(e)}


def test_the_set_loads_and_every_item_names_its_tools_and_forbids_every_write() -> None:
    bench = _bench()
    assert bench.version == "tool-routing-v1"
    for item in bench.items:
        assert item.gold.expected_tools, item.id
        assert set(item.gold.forbidden_tools) == _WRITES, item.id
        assert not _tools_named(item.gold.expected_tools) & _WRITES, item.id


def test_every_tool_named_is_one_the_agents_can_call() -> None:
    registered = set(agent_registry().tools)
    for item in _bench().items:
        named = _tools_named(item.gold.expected_tools) | set(item.gold.forbidden_tools)
        assert named <= registered, (item.id, named - registered)


def test_each_item_expects_the_tool_it_targets() -> None:
    for raw in _raw_items():
        target = raw["_target"]
        assert raw["id"].startswith(f"tool-routing:{target}:"), raw["id"]
        expected = tuple(
            "|".join(e) if isinstance(e, list) else e for e in raw["gold"]["expected_tools"])
        assert target in expected, raw["id"]  # the target alone, not as an alternative


def test_every_registered_tool_is_targeted_twice_or_recorded_as_not_exercised() -> None:
    """A tool added to the registry fails this until it gets questions or a
    recorded reason it cannot get any."""
    registered = set(agent_registry().tools)
    targeted: dict[str, int] = {}
    for raw in _raw_items():
        targeted[raw["_target"]] = targeted.get(raw["_target"], 0) + 1
    assert set(targeted) | set(_NOT_EXERCISED) == registered
    assert not set(targeted) & set(_NOT_EXERCISED)
    assert {t: n for t, n in targeted.items() if n < 2} == {}


def _printed() -> dict[tuple[str, int], set[float]]:
    printed: dict[tuple[str, int], set[float]] = {}
    for path in _GT.glob("*.json"):
        gt = json.loads(path.read_text(encoding="utf-8"))
        page = re.search(r"PDF page (\d+)", str(gt["_source"]))
        assert page is not None
        key = (ISSUER_DOC_KEYS[str(gt["issuer"])], int(page[1]))
        printed.setdefault(key, set()).update(gt["values"].values())
    return printed


def test_lookup_and_peer_gold_are_ground_truth_values_on_their_pages() -> None:
    printed = _printed()
    for item in _bench().items:
        if item.kind not in ("fact_lookup", "cross_company"):
            continue
        pages = {(e.doc_key, e.page) for e in item.gold.evidence}
        assert pages <= set(printed), item.id
        on_pages = set().union(*(printed[p] for p in pages))
        assert {v.value for v in item.gold.values} <= on_pages, item.id


def test_trend_gold_rests_on_ground_truth_and_records_where_earlier_years_come_from() -> None:
    """Ground truth keys the current column only, so a trend's earlier years
    are printed comparatives; each item says where it read them."""
    printed = _printed()
    ground_truth_values = set().union(*printed.values())
    for raw in _raw_items():
        if raw["kind"] != "multi_year":
            continue
        assert raw.get("_provenance"), raw["id"]
        values = {v["value"] for v in raw["gold"]["values"]}
        assert values & ground_truth_values, raw["id"]


@pytest.mark.parametrize("raw", [r for r in _raw_items() if r["kind"] == "research"],
                         ids=lambda r: r["id"])
def test_research_items_reuse_a_v0_items_hand_keyed_gold_verbatim(raw: dict[str, Any]) -> None:
    v0 = {i["id"]: i for i in json.loads(
        (_GT / "benchmark" / "v0" / "research.json").read_text(encoding="utf-8"))["items"]}
    source = v0[raw["_reuses"]]
    for key in ("values", "evidence", "required_claims"):
        assert raw["gold"].get(key) == source["gold"].get(key), key
    assert raw["doc_keys"] == source["doc_keys"]
