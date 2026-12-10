"""The eval gate's pure core: which eval covers which operation, the strict
no-drop regression rule (spec §10.1), and when eval evidence goes stale
(spec §5.4). No I/O; imports only stdlib and core."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from fdi.shared.llm.call import Operation

# The longest prompt text the registry stores (spec sec 5.1): a draft saved
# through the admin API and a version imported from another environment are
# both refused past it, and when empty or only whitespace.
MAX_PROMPT_CHARS: Final = 100_000

# The one API job kind whose runs may carry `llm_overrides` (registry R4 adds
# the kind; spec sec 2: no other path serves a draft).
LLM_EVAL_JOB: Final = "llm_eval"
# An `llm_eval` job's runs bill the ledger under `eval_<source>`
# (`fdi.shared.llm.usage.EVAL_SOURCE_PREFIX`), so eval spend is never read as
# product spend -- and, being owned by the admin who started the eval, still
# counts against their daily cap. They are also READ-ONLY: every write tool
# refuses, and the supervisor records no Research session (spec sec 2).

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
    # R4 final review ruling C1(a): review-only until a harness exercises
    # them. An S1 eval never reaches `report.write` (eval runs record no
    # Research session, so no report is written) nor `ask.turn` (only the
    # legacy AskGraph and ask.py use it; /ask runs the supervisor) -- an eval
    # of either would "pass" without ever running the draft.
    Operation.REPORT_WRITE: None,
    Operation.ASK_TURN: None,
    Operation.FOG_MAPPING: EvalPlan("fog", ("TCS", "RIL", "REMC")),
    # Review only: no eval.
    Operation.SEMANTIC_CLASSIFY: None,
    Operation.EXTRACT_FIELD: None,
    Operation.EVAL_JUDGE: None,
}


# Which Operation a registered prompt serves (registry R4): a prompt draft is
# evaluated by its operation's eval. `extract_unit` is part of
# `extract.field` (spec sec 5.4).
PROMPT_OPERATION: Final[Mapping[str, Operation]] = {
    "understand": Operation.UNDERSTAND,
    "plan": Operation.PLAN,
    "research": Operation.RESEARCH_TURN,
    "verify_qualitative": Operation.VERIFY_QUALITATIVE,
    "synthesize": Operation.SYNTHESIZE,
    "extraction": Operation.EXTRACTION_TURN,
    "analytics": Operation.ANALYTICS_TURN,
    "comparison": Operation.COMPARISON_TURN,
    "research_report": Operation.REPORT_WRITE,
    "ask": Operation.ASK_TURN,
    "semantic_classify": Operation.SEMANTIC_CLASSIFY,
    "fog_mapping": Operation.FOG_MAPPING,
    "extract_field": Operation.EXTRACT_FIELD,
    "extract_unit": Operation.EXTRACT_FIELD,
    "eval_judge": Operation.EVAL_JUDGE,
}


def prompts_of(op: Operation) -> tuple[str, ...]:
    """The prompt names serving `op`, sorted."""
    return tuple(sorted(n for n, o in PROMPT_OPERATION.items() if o is op))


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
    """`drops` holds one line per failure, in one of two formats:
    `"<kind> missing on draft"`, or `"<kind>.<metric> <live>→<draft>"` with
    both values at 2 decimals -- or at as many more as it takes for them to
    differ, so a real drop never reads "0.90→0.90"."""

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
                drops.append(f"{kind}.{metric} {_pair(a, b)}")
    regressed = sorted(i for i, ok in live.items.items() if ok and not draft.items.get(i, False))
    return Verdict(passed=not drops and not regressed, drops=drops, regressed_items=regressed)


def _pair(a: float, b: float) -> str:
    """`a→b` at 2 decimals, widened until the two strings differ (up to 17
    digits, past which two distinct floats always print apart)."""
    for digits in range(2, 18):
        left, right = f"{a:.{digits}f}", f"{b:.{digits}f}"
        if left != right:
            return f"{left}→{right}"
    return f"{a!r}→{b!r}"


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


# The longest one eval may take, from its row's `created_at` (R4 final review
# I2): items x the per-item wait could otherwise hold a job slot and both
# agent slots for a day. A full S1 eval (about 100 items, two runs each,
# minutes per run) fits in 4 hours. The ONE source of the deadline (Task
# 5.0): the worker fails an eval that runs past it (`llm_eval.run_eval`),
# `start_eval` reaps a row still queued or running past it -- and stops
# counting it as the eval in flight -- and the gate reads such a row as
# failed with `ABANDONED`, never as still running.
EVAL_DEADLINE_SECONDS: Final = 4 * 3_600.0
ABANDONED: Final = "abandoned (deadline passed)"
# An eval run in one of these is not finished (yet).
UNFINISHED: Final = ("queued", "running")
