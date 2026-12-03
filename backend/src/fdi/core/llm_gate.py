"""The eval gate's pure core: which eval covers which operation, the strict
no-drop regression rule (spec §10.1), and when eval evidence goes stale
(spec §5.4). No I/O; imports only stdlib and core."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from fdi.core.llm_call import Operation

_S1_ALL: Final = ("fact_lookup", "calculation", "cross_company", "research", "unanswerable")

# The metrics the gate compares, in report order.
_METRICS: Final = ("accuracy", "citation_validity", "completion_rate")


@dataclass(frozen=True)
class EvalPlan:
    """`kind` "s1": `subset` holds S1 benchmark kinds. `kind` "fog": `subset`
    holds ground-truth issuers."""

    kind: Literal["s1", "fog"]
    subset: tuple[str, ...]


EVAL_FOR: Final[Mapping[Operation, EvalPlan | None]] = {
    Operation.UNDERSTAND: EvalPlan("s1", _S1_ALL),
    Operation.PLAN: EvalPlan("s1", _S1_ALL),
    Operation.RESEARCH_TURN: EvalPlan("s1", _S1_ALL),
    Operation.VERIFY_QUALITATIVE: EvalPlan("s1", _S1_ALL),
    Operation.SYNTHESIZE: EvalPlan("s1", _S1_ALL),
    Operation.EXTRACTION_TURN: EvalPlan("s1", ("fact_lookup", "calculation")),
    Operation.ANALYTICS_TURN: EvalPlan("s1", ("calculation",)),
    Operation.COMPARISON_TURN: EvalPlan("s1", ("cross_company",)),
    Operation.REPORT_WRITE: EvalPlan("s1", ("research",)),
    Operation.ASK_TURN: EvalPlan("s1", ("fact_lookup", "unanswerable")),
    Operation.FOG_MAPPING: EvalPlan("fog", ("TCS", "RIL", "REMC")),
    # Review only: no eval.
    Operation.SEMANTIC_CLASSIFY: None,
    Operation.EXTRACT_FIELD: None,
    Operation.EVAL_JUDGE: None,
}


@dataclass(frozen=True)
class KindScores:
    accuracy: float
    citation_validity: float
    completion_rate: float


@dataclass(frozen=True)
class EvalSide:
    """One side of a comparison. `items` maps item id -> correct.

    For an S1 eval, `per_kind` is keyed by benchmark kind and `items` by
    benchmark item id. For a FOG eval, 4.2 fills `per_kind` keyed by issuer
    (TCS, RIL, REMC) with the single metric in `accuracy` (the share of that
    issuer's ground-truth values matched; the other two fields 1.0 on both
    sides so they never drop) and `items` keyed by ground-truth value id,
    True when matched."""

    per_kind: Mapping[str, KindScores]
    items: Mapping[str, bool]


@dataclass(frozen=True)
class Verdict:
    passed: bool
    drops: list[str]
    regressed_items: list[str]


def regression(live: EvalSide, draft: EvalSide) -> Verdict:
    """Strict no-drop: pass only when no metric of any kind present on live
    decreased, no such kind is missing on draft, and no item went True->False.
    Exact float comparison, no tolerance: both sides come from the same scorer.
    A kind only on the draft is ignored."""
    drops: list[str] = []
    for kind, lv in live.per_kind.items():
        dv = draft.per_kind.get(kind)
        if dv is None:
            drops.append(f"{kind} missing on draft")
            continue
        for metric in _METRICS:
            a: float = getattr(lv, metric)
            b: float = getattr(dv, metric)
            if b < a:
                drops.append(f"{kind}.{metric} {a:.2f}→{b:.2f}")
    regressed = sorted(i for i, ok in live.items.items() if ok and not draft.items.get(i, False))
    return Verdict(passed=not drops and not regressed, drops=drops, regressed_items=regressed)


def is_stale(
    eval_versions: Mapping[str, int],
    live_now: Mapping[str, int],
    draft_hash_then: str,
    draft_hash_now: str,
) -> bool:
    """Eval evidence is stale when any version it was run against differs from
    live now (a missing key counts), or the draft changed. Model configs have
    no hash, so 4.2/4.3 pass a fingerprint of the model draft's fields (or its
    `updated_at` ISO string) as the hash."""
    if draft_hash_then != draft_hash_now:
        return True
    return any(live_now.get(k) != v for k, v in eval_versions.items())
