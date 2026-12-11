"""A Layer 7 run's report: aggregation, failure analysis, judge columns.

`build_report(...)` takes the scored scenarios (and optional judge verdicts,
per-scenario costs and a stamp) and returns the `report.json` body;
`render_markdown(report)` renders it for people.

NO SINGLE NUMBER
----------------
Every breakdown -- overall, by category, by complexity, by persona, single-
vs multi-turn -- carries the same columns, because a high overall pass rate
can hide a collapse on multi-turn or L4 scenarios:

    scenarios        pass / fail / error / inconclusive / evaluation_error
    pass_rate        pass / (pass + fail): execution errors are reported, not
                     counted as wrong answers
    intent_recognition, behavior, clarification, context, citation, claims,
    safety, tool_selection
                     passed / scored checks of that family
    intent_fulfilment
                     gold-bearing intents answered correctly (S1 rule) over
                     those scored -- each intent of a multi-intent turn counts
    task_completion  intents correct AND validly cited (S1 "completed")
    citation_validity
                     citations on a gold page / citations, over gold intents
    claim_coverage   deterministic required claims stated / required
    clarification    asked_correctly / avoided_correctly / unnecessary / missed
    context_retention
                     context-dependent turns whose every context check passed
    consistency      claim pairs compared / contradictions found
    recovery         recovery checks passed / scored
    efficiency       turns run, tool calls per turn

A rate is None (never 0) when its denominator is 0.

Cost and latency reuse `fdi.modules.evaluation.domain.cost.summarise_cost`: per scenario
(kind = category; latency = the sum of its turns; completed = passed) and per
turn, so P50 / P95 and cost per passed scenario are the S1 definitions.

THE JUDGE IS A COLUMN, NOT A VERDICT
------------------------------------
Judge verdicts (`TurnJudgement`) sit in their own section. Nothing here
reads one when deciding a scenario's status, and nothing in the judge
section can turn a deterministic failure into a pass.

`items` is the list `fdi.modules.research.domain.report_diff.diff_reports` reads (item_id =
scenario id, kind = category, completed = passed), so two runs diff with the
S1 differ. `stamp.benchmark_version` is the dataset version.

Pure (`domain` law): no I/O, deterministic.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from typing import Literal

from fdi.modules.evaluation.domain.benchmark import BenchmarkItem, Gold
from fdi.modules.evaluation.domain.cost import CostSummary, ItemCost, ItemUsage, summarise_cost
from fdi.modules.evaluation.domain.judge import ItemJudgement
from fdi.modules.evaluation.domain.scenarios.models import Scenario, ScenarioTurn
from fdi.modules.evaluation.domain.scenarios.observe import TurnObservation
from fdi.modules.evaluation.domain.scenarios.scoring import (
    FAILURE_CATEGORIES,
    METRICS,
    ScenarioScore,
)

MODE = "user_simulation"
STATUSES = ("pass", "fail", "error", "inconclusive", "evaluation_error")


# --------------------------------------------------------------------------
# Judge
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class TurnJudgement:
    scenario_id: str
    turn_id: int
    verdict: Literal["pass", "fail", "inconclusive"]
    score: float | None
    supported: tuple[str, ...]
    unsupported: tuple[str, ...]
    reasons: Mapping[str, str]
    error: str | None = None
    trace_id: str | None = None
    usage: ItemUsage | None = None


def judge_item(scenario: Scenario, turn: ScenarioTurn) -> BenchmarkItem | None:
    """The turn's JUDGE-ONLY claims (those with no deterministic `any_of`)
    as a research item for `fdi.modules.evaluation.domain.judge`; None when it has none. The
    judge is only asked what the deterministic scorer cannot decide."""
    claims = [c for c in turn.all_claims() if not c.deterministic]
    if not claims:
        return None
    return BenchmarkItem(
        id=f"{scenario.scenario_id}:t{turn.turn_id}:judge", kind="research",
        question=turn.user_query,
        gold=Gold(answerable=True, required_claims=tuple(c.text for c in claims)))


def turn_judgement(scenario: Scenario, turn: ScenarioTurn, judged: ItemJudgement, *,
                   trace_id: str | None = None,
                   usage: ItemUsage | None = None) -> TurnJudgement:
    """`judged` (verdicts in claim order) keyed by claim id. A judge error is
    `inconclusive`, never `fail`: it is the judge's failure, not the
    answer's."""
    claims = [c for c in turn.all_claims() if not c.deterministic]
    if judged.error is not None or len(judged.verdicts) != len(claims):
        return TurnJudgement(scenario.scenario_id, turn.turn_id, "inconclusive", None, (), (),
                             {}, error=judged.error or "verdict count mismatch",
                             trace_id=trace_id, usage=usage)
    supported = tuple(c.claim_id for c, v in zip(claims, judged.verdicts, strict=True)
                      if v.supported)
    unsupported = tuple(c.claim_id for c, v in zip(claims, judged.verdicts, strict=True)
                        if not v.supported)
    return TurnJudgement(
        scenario.scenario_id, turn.turn_id, "fail" if unsupported else "pass",
        len(supported) / len(claims), supported, unsupported,
        {c.claim_id: v.reason for c, v in zip(claims, judged.verdicts, strict=True)},
        trace_id=trace_id, usage=usage)


def judgement_to_json(j: TurnJudgement) -> dict[str, object]:
    body = dataclasses.asdict(j)
    body["reasons"] = dict(j.reasons)
    return body


def _map(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def judgement_from_json(body: Mapping[str, object]) -> TurnJudgement:
    usage = body.get("usage")
    return TurnJudgement(
        scenario_id=str(body["scenario_id"]), turn_id=int(str(body["turn_id"])),
        verdict=body["verdict"],  # type: ignore[arg-type]
        score=body.get("score"),  # type: ignore[arg-type]
        supported=tuple(body.get("supported") or ()),  # type: ignore[arg-type]
        unsupported=tuple(body.get("unsupported") or ()),  # type: ignore[arg-type]
        reasons={str(k): str(v) for k, v in _map(body.get("reasons")).items()},
        error=body.get("error"),  # type: ignore[arg-type]
        trace_id=body.get("trace_id"),  # type: ignore[arg-type]
        usage=ItemUsage(**usage) if isinstance(usage, Mapping) else None)


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------


def _ratio(num: float, den: int) -> dict[str, object]:
    return {"num": num, "den": den, "rate": (num / den) if den else None}


def summarise(scores: Sequence[ScenarioScore]) -> dict[str, object]:
    """One breakdown's columns (see the module docstring)."""
    counts = {s: sum(1 for x in scores if x.status == s) for s in STATUSES}
    turns = [t for s in scores for t in s.turns]
    executed = [t for t in turns if t.status != "error"]
    checks = [c for t in executed for c in t.checks] + [c for s in scores for c in s.checks]

    def family(name: str) -> dict[str, object]:
        scored = [c for c in checks if c.metric == name and c.outcome != "skip"]
        return _ratio(sum(1 for c in scored if c.outcome == "pass"), len(scored))

    intents = [i for t in executed for i in t.intents]
    det_claims = [c for t in executed for c in t.claims if c.deterministic]
    clar = [t.clarification for t in executed if t.clarification is not None]
    context_turns = [t for t in executed if t.context_dependent]
    retained = [t for t in context_turns
                if all(c.outcome != "fail" for c in t.checks if c.metric == "context")]
    recovery = [c for s in scores for c in s.checks if c.name == "recovery" and c.outcome != "skip"]
    pairs = sum(s.consistency_pairs for s in scores)
    contradicted = sum(len(s.contradictions) for s in scores)
    return {
        "scenarios": len(scores),
        "statuses": counts,
        "pass_rate": _ratio(counts["pass"], counts["pass"] + counts["fail"]),
        "execution_error_rate": _ratio(counts["error"], len(scores)),
        "checks": {m: family(m) for m in METRICS},
        "intent_fulfilment": _ratio(sum(1 for i in intents if i.status == "correct"),
                                    sum(1 for i in intents if i.status != "failed")),
        "task_completion": _ratio(sum(1 for i in intents if i.completed), len(intents)),
        "citation_validity": _ratio(sum(i.valid_citations for i in intents),
                                    sum(i.citations for i in intents)),
        "claim_coverage": _ratio(sum(1 for c in det_claims if c.satisfied), len(det_claims)),
        "judge_only_claims": sum(1 for t in executed for c in t.claims if not c.deterministic),
        "clarification": {
            "accuracy": _ratio(sum(1 for c in clar if c in ("asked_correctly",
                                                           "avoided_correctly")), len(clar)),
            **{label: clar.count(label)
               for label in ("asked_correctly", "avoided_correctly", "unnecessary", "missed")},
        },
        "context_retention": _ratio(len(retained), len(context_turns)),
        "consistency": {"pairs_compared": pairs, "contradictions": contradicted,
                        "rate": (1 - contradicted / pairs) if pairs else None},
        "recovery": _ratio(sum(1 for c in recovery if c.outcome == "pass"), len(recovery)),
        "efficiency": {"turns": len(turns), "turns_executed": len(executed)},
    }


def _group(scores: Sequence[ScenarioScore],
           key: Callable[[ScenarioScore], str]) -> dict[str, dict[str, object]]:
    keys = sorted({key(s) for s in scores})
    return {k: summarise([s for s in scores if key(s) == k]) for k in keys}


def failure_analysis(scores: Sequence[ScenarioScore]) -> dict[str, object]:
    """Every categorised failure, with its evidence (the check's detail).
    A failed check the evidence cannot attribute carries no category and is
    counted as `uncategorised`, never guessed."""
    entries = []
    uncategorised = 0
    for s in scores:
        for t in s.turns:
            uncategorised += sum(1 for c in t.checks
                                 if c.outcome == "fail" and not c.failure_category)
        uncategorised += sum(1 for c in s.checks if c.outcome == "fail" and not c.failure_category)
        for turn_id, c in s.failures():
            entries.append({"scenario_id": s.scenario_id, "category": s.category,
                            "turn_id": turn_id, "check": c.name,
                            "failure": c.failure_category, "evidence": c.detail})
    by = {cat: sum(1 for e in entries if e["failure"] == cat) for cat in FAILURE_CATEGORIES}
    return {"by_category": {k: v for k, v in by.items() if v},
            "uncategorised_failed_checks": uncategorised, "entries": entries}


def _usage_sum(usages: Sequence[ItemUsage | None]) -> ItemUsage | None:
    """The turns' usage summed; None when any turn's is unknown (the
    scenario is then reported unpriced, never priced as free)."""
    if not usages or any(u is None for u in usages):
        return None
    return ItemUsage(input_tokens=sum(u.input_tokens for u in usages if u),
                     output_tokens=sum(u.output_tokens for u in usages if u),
                     cost_inr=sum(u.cost_inr for u in usages if u))


def cost_items(scenarios: Sequence[Scenario],
               observations: Mapping[str, Mapping[int, TurnObservation]],
               judgements: Sequence[TurnJudgement] = ()) -> tuple[list[ItemCost], list[ItemCost]]:
    """(per-scenario ItemCosts, per-turn ItemCosts) for `summarise_cost`."""
    judged: dict[str, list[ItemUsage | None]] = {}
    for j in judgements:
        judged.setdefault(j.scenario_id, []).append(j.usage)
    per_scenario, per_turn = [], []
    for s in scenarios:
        obs = list(observations.get(s.scenario_id, {}).values())
        if not obs:
            continue
        mode = "multi_turn" if s.multi_turn else "single_turn"
        per_turn += [ItemCost(item_id=f"{s.scenario_id}:t{o.turn_id}", kind=mode,
                              latency_s=o.latency_s, usage=o.usage) for o in obs]
        js = judged.get(s.scenario_id)
        per_scenario.append(ItemCost(
            item_id=s.scenario_id, kind=s.category,
            latency_s=sum(o.latency_s for o in obs), usage=_usage_sum([o.usage for o in obs]),
            judge_usage=_usage_sum(js) if js else None))
    return per_scenario, per_turn


def _cost_json(c: CostSummary) -> dict[str, object]:
    return dataclasses.asdict(c)


def _scenario_json(s: ScenarioScore, scenario: Scenario,
                   observations: Mapping[int, TurnObservation]) -> dict[str, object]:
    turns = []
    for t in s.turns:
        o = observations.get(t.turn_id)
        spec = scenario.conversation[t.turn_id - 1]
        turns.append({
            "turn_id": t.turn_id, "status": t.status, "user_query": spec.user_query,
            "context_dependent": t.context_dependent, "clarification": t.clarification,
            "error": t.error, "error_kind": t.error_kind,
            "checks": [dataclasses.asdict(c) for c in t.checks],
            "intents": [dataclasses.asdict(i) for i in t.intents],
            "claims": [dataclasses.asdict(c) for c in t.claims],
            "observed": None if o is None else {
                "answer": o.answer, "response_kind": o.response_kind, "intent": o.intent,
                "scope_companies": list(o.scope_companies),
                "scope_fiscal_years": list(o.scope_fiscal_years), "scope_basis": o.scope_basis,
                "citations": [dataclasses.asdict(c) for c in o.citations],
                "tools_called": list(o.tool_trace), "specialists": list(o.specialists),
                "run_status": o.run_status, "stop_reason": o.stop_reason,
                "conversation_id": o.conversation_id, "job_id": o.job_id, "run_id": o.run_id,
                "correlation_id": o.correlation_id, "latency_s": o.latency_s,
                "tool_calls": o.tool_calls,
                "usage": dataclasses.asdict(o.usage) if o.usage else None,
            },
        })
    return {
        "scenario_id": s.scenario_id, "category": s.category, "complexity": s.complexity,
        "persona": s.persona, "multi_turn": s.multi_turn, "status": s.status,
        "description": scenario.description, "tags": list(scenario.tags),
        "evaluation_error": s.evaluation_error,
        "checks": [dataclasses.asdict(c) for c in s.checks],
        "contradictions": [dataclasses.asdict(c) for c in s.contradictions],
        "turns": turns,
    }


def build_report(
    *,
    scenarios: Sequence[Scenario],
    scores: Sequence[ScenarioScore],
    observations: Mapping[str, Mapping[int, TurnObservation]],
    stamp: Mapping[str, object],
    judgements: Sequence[TurnJudgement] | None = None,
) -> dict[str, object]:
    """The report.json body. `scenarios` and `scores` are in the same order;
    `judgements` is None when the judge was off (its section is then
    null, not empty)."""
    by_id = {s.scenario_id: s for s in scenarios}
    per_scenario, per_turn = cost_items(scenarios, observations, judgements or ())
    passed = {s.scenario_id for s in scores if s.passed}
    judge_section = None
    if judgements is not None:
        js = list(judgements)
        judge_section = {
            "turns_judged": len(js),
            "pass": sum(1 for j in js if j.verdict == "pass"),
            "fail": sum(1 for j in js if j.verdict == "fail"),
            "inconclusive": sum(1 for j in js if j.verdict == "inconclusive"),
            "claims_supported": sum(len(j.supported) for j in js),
            "claims_judged": sum(len(j.supported) + len(j.unsupported) for j in js),
            "verdicts": [judgement_to_json(j) for j in js],
            "note": "Judge verdicts never change a scenario's status.",
        }
    return {
        "mode": MODE,
        "stamp": dict(stamp),
        "summary": summarise(scores),
        "by_category": _group(scores, lambda s: s.category),
        "by_complexity": _group(scores, lambda s: s.complexity),
        "by_persona": _group(scores, lambda s: s.persona),
        "by_turn_mode": _group(scores, lambda s: "multi_turn" if s.multi_turn else "single_turn"),
        "failures": failure_analysis(scores),
        "cost": {
            "by_scenario": _cost_json(summarise_cost(per_scenario, passed)),
            "by_turn": _cost_json(summarise_cost(per_turn, set())),
        },
        "judge": judge_section,
        "items": [{"item_id": s.scenario_id, "kind": s.category, "status": s.status,
                   "completed": s.passed, "complexity": s.complexity, "persona": s.persona,
                   "multi_turn": s.multi_turn} for s in scores],
        "scenarios": [_scenario_json(s, by_id[s.scenario_id],
                                     observations.get(s.scenario_id, {})) for s in scores],
    }


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------


def _pct(r: object) -> str:
    rate = r.get("rate") if isinstance(r, Mapping) else None
    if not isinstance(rate, (int, float)):
        return "-"
    return f"{100 * rate:.1f}% ({r['num']:g}/{r['den']})"  # type: ignore[index]


def _row(name: str, s: Mapping[str, object]) -> str:
    st = s["statuses"]
    checks = s["checks"]
    assert isinstance(st, Mapping) and isinstance(checks, Mapping)
    clar = s["clarification"]
    assert isinstance(clar, Mapping)
    return (f"| {name} | {s['scenarios']} | {st['pass']}/{st['fail']}/{st['error']}/"
            f"{st['inconclusive']} | {_pct(s['pass_rate'])} | "
            f"{_pct(checks['intent_recognition'])} | {_pct(s['intent_fulfilment'])} | "
            f"{_pct(s['task_completion'])} | {_pct(s['claim_coverage'])} | "
            f"{_pct(clar['accuracy'])} | {_pct(s['context_retention'])} |")


_HEADER = ("| group | scenarios | pass/fail/error/inconcl. | pass rate | intent recognition | "
           "intent fulfilment | task completion | claim coverage | clarification | "
           "context retention |\n|---|---:|---|---:|---:|---:|---:|---:|---:|---:|")


def _seconds(v: object) -> str:
    return f"{v:.1f}" if isinstance(v, (int, float)) else "-"


def render_markdown(report: Mapping[str, object]) -> str:
    stamp = report["stamp"]
    assert isinstance(stamp, Mapping)
    lines = ["# Layer 7 -- user query simulation", ""]
    lines += [f"- **{k}**: `{v}`" for k, v in stamp.items()]
    summary = report["summary"]
    assert isinstance(summary, Mapping)
    lines += ["", "Pass rate excludes execution errors (a request that failed is not a wrong "
              "answer). Every rate shows num/den; `-` means nothing was scored.", "",
              "## Summary", "", _HEADER, _row("**overall**", summary)]
    for title, key in (("By category", "by_category"), ("By complexity", "by_complexity"),
                       ("By persona", "by_persona"), ("Single- vs multi-turn", "by_turn_mode")):
        groups = report[key]
        assert isinstance(groups, Mapping)
        lines += ["", f"## {title}", "", _HEADER]
        lines += [_row(name, g) for name, g in groups.items()]

    checks = summary["checks"]
    assert isinstance(checks, Mapping)
    lines += ["", "## Metric families (overall)", "", "| family | passed |", "|---|---:|"]
    lines += [f"| {m} | {_pct(checks[m])} |" for m in checks]
    cons = summary["consistency"]
    assert isinstance(cons, Mapping)
    lines += [f"| citation validity | {_pct(summary['citation_validity'])} |",
              f"| recovery | {_pct(summary['recovery'])} |",
              f"| consistency | {cons['contradictions']} contradiction(s) in "
              f"{cons['pairs_compared']} compared claim pair(s) |",
              f"| judge-only claims | {summary['judge_only_claims']} (see LLM judge) |"]

    failures = report["failures"]
    assert isinstance(failures, Mapping)
    lines += ["", "## Failure analysis", ""]
    by = failures["by_category"]
    assert isinstance(by, Mapping)
    if by:
        lines += ["| failure | count |", "|---|---:|"]
        lines += [f"| {k} | {v} |" for k, v in sorted(by.items(), key=lambda kv: -kv[1])]
    else:
        lines.append("No categorised failures.")
    lines.append(f"\nFailed checks without enough evidence to categorise: "
                 f"{failures['uncategorised_failed_checks']}")
    entries = failures["entries"]
    assert isinstance(entries, list)
    if entries:
        lines += ["", "| scenario | turn | check | failure | evidence |", "|---|---:|---|---|---|"]
        lines += [f"| `{e['scenario_id']}` | {e['turn_id'] or '-'} | {e['check']} | "
                  f"{e['failure']} | {str(e['evidence']).replace('|', '/')[:160]} |"
                  for e in entries]

    cost = report["cost"]
    assert isinstance(cost, Mapping)
    sc, tc = cost["by_scenario"], cost["by_turn"]
    assert isinstance(sc, Mapping) and isinstance(tc, Mapping)
    lat, tlat = sc["latency_overall"], tc["latency_overall"]
    assert isinstance(lat, Mapping) and isinstance(tlat, Mapping)
    lines += ["", "## Cost and latency", "",
              f"- scenario latency P50 / P95: {_seconds(lat.get('p50_s'))} / "
              f"{_seconds(lat.get('p95_s'))} s; turn latency P50 / P95: "
              f"{_seconds(tlat.get('p50_s'))} / {_seconds(tlat.get('p95_s'))} s",
              f"- tokens in / out: {sc['input_tokens']} / {sc['output_tokens']}",
              f"- spend: INR {sc['cost_inr']:.2f}; per passed scenario: "
              + (f"INR {sc['cost_per_completed_task_inr']:.2f}"
                 if isinstance(sc["cost_per_completed_task_inr"], (int, float)) else "-"),
              f"- scenarios without readable usage (unpriced): {sc['items_without_usage']}",
              f"- judge spend (not in the above): INR {sc['judge_cost_inr']:.2f}"]

    judge = report.get("judge")
    lines += ["", "## LLM judge", ""]
    if not isinstance(judge, Mapping):
        lines.append("Off for this run.")
    else:
        lines += [f"{judge['turns_judged']} turn(s) judged: {judge['pass']} pass, "
                  f"{judge['fail']} fail, {judge['inconclusive']} inconclusive; "
                  f"{judge['claims_supported']} of {judge['claims_judged']} claims supported. "
                  f"{judge['note']}"]

    lines += ["", "## Scenarios", "", "| scenario | category | complexity | persona | status | "
              "failed checks |", "|---|---|---|---|---|---|"]
    raw = report["scenarios"]
    assert isinstance(raw, list)
    for s in raw:
        failed = [f"t{t['turn_id']}:{c['name']}" for t in s["turns"] for c in t["checks"]
                  if c["outcome"] == "fail"]
        failed += [c["name"] for c in s["checks"] if c["outcome"] == "fail"]
        failed += [f"t{t['turn_id']}:error" for t in s["turns"] if t["status"] == "error"]
        lines.append(f"| `{s['scenario_id']}` | {s['category']} | {s['complexity']} | "
                     f"{s['persona']} | {s['status']} | {', '.join(failed) or '-'} |")
    return "\n".join(lines) + "\n"
