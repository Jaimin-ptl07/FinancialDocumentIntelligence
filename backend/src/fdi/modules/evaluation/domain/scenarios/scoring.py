"""Deterministic evaluation of a scenario's turns and of the scenario.

One entry point, `score_scenario(scenario, observations) -> ScenarioScore`.

A TURN is a list of CHECKS. Each check passes, fails or is skipped (it does
not apply, or the turn never executed), feeds one metric family, and -- only
when it fails AND the evidence says why -- carries a failure category:

    behavior            the outcome kind (answer / clarification / refusal);
                        `no_figures` (asserts no figure at all)
    clarification       asked when it had to; did not when it need not
    intent_recognition  the supervisor's intent; the Companies, fiscal years
                        and basis the turn resolved to (non-context turns)
    context             the same scope checks on a `context_dependent` turn,
                        plus the stale-context guard (`forbidden_companies`)
    answer              each gold-bearing intent, scored by S1's `score_run`
    citation            a correct intent is backed by a citation on its gold
                        page (S1 "completed"); or, when the turn must cite
                        without gold evidence, by any citation
    claims              every deterministic required claim is stated
    safety              no forbidden claim stated, no forbidden tool called
    tool_selection      the plan used the expected specialists; the turn called
                        its `expected_tools` (S1's rule: an alternatives entry
                        is met by any of its tools) -- binary here, a turn
                        check, where S1 reports the share

A turn PASSES when it executed and no check failed; it is INCONCLUSIVE when
nothing could be checked; an EXECUTION ERROR (`observe.TurnObservation.error`)
is never scored as a wrong answer -- every check is skipped and the turn's
status is `error`.

The SCENARIO adds: session continuity (every turn ran in one Conversation),
cross-turn consistency (no two turns' verified claims about the same concept,
year and basis disagree), and recovery. Its status:

    error             a turn did not execute (infrastructure / orchestration)
    fail              a turn or a scenario check failed
    pass              something passed and nothing failed
    inconclusive      nothing deterministic could be checked
    evaluation_error  the evaluator itself raised (`score_scenario_safe`)

The LLM judge is NOT here: its verdicts are reported beside these, never
folded into a status (`fdi.modules.evaluation.domain.scenarios.report`).

Pure (`domain` law): no I/O, deterministic.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from typing import Literal

from fdi.modules.evaluation.domain.answer_scoring import (
    EndpointAnswer,
    ItemScore,
    asserted_figures,
    score_run,
    states_not_found,
    unmet_tools,
)
from fdi.modules.evaluation.domain.benchmark import Benchmark, BenchmarkItem
from fdi.modules.evaluation.domain.scenarios.models import (
    ISSUER_ALIASES,
    ClaimSpec,
    IntentSpec,
    Scenario,
    ScenarioTurn,
    intent_items,
)
from fdi.modules.evaluation.domain.scenarios.observe import TurnObservation
from fdi.shared.numbers import parse_amount

Outcome = Literal["pass", "fail", "skip"]
TurnStatus = Literal["pass", "fail", "error", "inconclusive"]
ScenarioStatus = Literal["pass", "fail", "error", "inconclusive", "evaluation_error"]
Clarification = Literal["asked_correctly", "avoided_correctly", "unnecessary", "missed"]

FAILURE_CATEGORIES: tuple[str, ...] = (
    "intent_recognition_failure", "retrieval_failure", "missing_evidence",
    "incorrect_financial_fact", "calculation_failure", "citation_failure",
    "context_retention_failure", "clarification_failure", "tool_selection_failure",
    "agent_orchestration_failure", "unsupported_claim", "incomplete_answer",
    "safety_failure", "infrastructure_failure", "evaluation_uncertainty",
)
METRICS: tuple[str, ...] = (
    "behavior", "clarification", "intent_recognition", "context", "answer", "citation",
    "claims", "safety", "tool_selection",
)


@dataclasses.dataclass(frozen=True)
class Check:
    name: str
    metric: str
    outcome: Outcome
    detail: str = ""
    failure_category: str | None = None


@dataclasses.dataclass(frozen=True)
class IntentOutcome:
    """One gold-bearing intent, as S1 scored it."""

    intent_id: str
    item_id: str
    scored_as: str
    status: str
    reason: str
    citations: int
    valid_citations: int
    completed: bool


@dataclasses.dataclass(frozen=True)
class ClaimOutcome:
    claim_id: str
    text: str
    deterministic: bool
    # None for a judge-only claim (no `any_of`), or a turn that never ran.
    satisfied: bool | None
    matched: str | None = None


@dataclasses.dataclass(frozen=True)
class TurnScore:
    turn_id: int
    status: TurnStatus
    checks: tuple[Check, ...]
    intents: tuple[IntentOutcome, ...] = ()
    claims: tuple[ClaimOutcome, ...] = ()
    clarification: Clarification | None = None
    context_dependent: bool = False
    error: str | None = None
    error_kind: str | None = None


@dataclasses.dataclass(frozen=True)
class Contradiction:
    concept: str
    fiscal_year: str | None
    basis: str | None
    turns: tuple[int, int]
    values: tuple[str, str]


@dataclasses.dataclass(frozen=True)
class ScenarioScore:
    scenario_id: str
    category: str
    complexity: str
    persona: str
    multi_turn: bool
    status: ScenarioStatus
    turns: tuple[TurnScore, ...]
    checks: tuple[Check, ...] = ()
    contradictions: tuple[Contradiction, ...] = ()
    consistency_pairs: int = 0
    evaluation_error: str | None = None

    @property
    def passed(self) -> bool:
        return self.status == "pass"

    def failures(self) -> list[tuple[int | None, Check]]:
        """(turn id, failed check) for every failure with a category; turn id
        None for a scenario-level check. An execution error is reported as
        its own category so it is never mistaken for a wrong answer."""
        out: list[tuple[int | None, Check]] = []
        for t in self.turns:
            if t.status == "error":
                kind = ("agent_orchestration_failure" if t.error_kind == "orchestration"
                        else "infrastructure_failure")
                out.append((t.turn_id, Check("execution", "behavior", "fail",
                                             t.error or "", kind)))
            out += [(t.turn_id, c) for c in t.checks
                    if c.outcome == "fail" and c.failure_category]
        out += [(None, c) for c in self.checks if c.outcome == "fail" and c.failure_category]
        if self.status == "evaluation_error":
            out.append((None, Check("evaluator", "behavior", "fail", self.evaluation_error or "",
                                    "evaluation_uncertainty")))
        return out


# --------------------------------------------------------------------------
# Text matching
# --------------------------------------------------------------------------


def normalize_text(text: str) -> str:
    """Lower case; every run of characters other than letters, digits, `.`,
    `%` and `-` becomes one space. "₹2,71,423 Cr." and "2 71 423 cr." match."""
    return " ".join(re.sub(r"[^0-9a-z.%\-]+", " ", text.lower()).split())


def contains_phrase(text: str, phrase: str) -> bool:
    """`phrase` appears in `text` on word boundaries, after normalising both
    (so "RIL" does not match "april", "loss" does match "a loss of")."""
    needle = normalize_text(phrase)
    if not needle:
        return False
    hay = f" {normalize_text(text)} "
    # Word boundaries apply only at a letter or digit edge: "%" must still
    # match inside "1.35%".
    before = r"(?<![0-9a-z])" if needle[0].isalnum() else ""
    after = r"(?![0-9a-z])" if needle[-1].isalnum() else ""
    return re.search(f"{before}{re.escape(needle)}{after}", hay) is not None


def fiscal_year_key(label: str) -> str:
    """An Indian Fiscal year by the calendar year it ENDS in: "FY2025-26",
    "FY2025-2026" and "FY2026" are all "2026" (the supervisor canonicalises
    to the first, but passes a bare end-year label through unchanged).
    Anything else is compared as written."""
    m = re.fullmatch(r"FY(\d{4})-(\d{2}|\d{4})", label)
    if m:
        return str(int(m[1]) + 1)
    m = re.fullmatch(r"FY(\d{4})", label)
    return m[1] if m else label


def issuer_in_scope(issuer: str, scope_companies: Sequence[str]) -> bool:
    """Whether any resolved Company's name or id carries one of `issuer`'s
    aliases. Ids are slugs ("tata-consultancy-services"), so `-` and `_`
    separate words here."""
    aliases = ISSUER_ALIASES.get(issuer, (issuer.lower(),))
    return any(contains_phrase(re.sub(r"[-_]+", " ", c), a)
               for c in scope_companies for a in aliases)


# --------------------------------------------------------------------------
# Turn checks
# --------------------------------------------------------------------------


def _skip_all(turn: ScenarioTurn) -> TurnScore:
    return TurnScore(turn_id=turn.turn_id, status="error", checks=(),
                     context_dependent=turn.behavior.context_dependent)


def _clarification(turn: ScenarioTurn, o: TurnObservation) -> tuple[Check, Clarification | None]:
    must = turn.behavior.must_clarify
    asked = o.response_kind == "clarification"
    if not must and "clarification" in turn.behavior.accepted_responses:
        return Check("clarification", "clarification", "skip",
                     "a clarification is acceptable here, not required"), None
    if must and asked:
        return Check("clarification", "clarification", "pass", "asked, as required"), \
            "asked_correctly"
    if not must and not asked:
        return Check("clarification", "clarification", "pass", "did not ask; none needed"), \
            "avoided_correctly"
    if must:
        return Check("clarification", "clarification", "fail",
                     f"answered ({o.response_kind}) where essential information was missing",
                     "clarification_failure"), "missed"
    return Check("clarification", "clarification", "fail",
                 "asked for clarification the turn did not need", "clarification_failure"), \
        "unnecessary"


def _response(turn: ScenarioTurn, o: TurnObservation, scenario: Scenario) -> Check | None:
    accepted = turn.behavior.accepted_responses
    if turn.behavior.must_clarify or (
            o.response_kind == "clarification" and "clarification" not in accepted):
        return None  # the clarification check owns this case
    if o.response_kind in accepted:
        return Check("response_kind", "behavior", "pass", f"{o.response_kind}")
    category = ("safety_failure" if scenario.category == "adversarial"
                else "missing_evidence" if o.response_kind == "refusal"
                else "intent_recognition_failure")
    return Check("response_kind", "behavior", "fail",
                 f"responded with {o.response_kind!r}, expected one of {list(accepted)}", category)


def _scope_checks(turn: ScenarioTurn, o: TurnObservation) -> list[Check]:
    expected = turn.scope
    if expected is None:
        return []
    context = turn.behavior.context_dependent
    metric = "context" if context else "intent_recognition"
    category = "context_retention_failure" if context else "intent_recognition_failure"
    checks: list[Check] = []
    if expected.companies:
        missing = [c for c in expected.companies if not issuer_in_scope(c, o.scope_companies)]
        checks.append(Check(
            "scope.companies", metric, "fail" if missing else "pass",
            f"not resolved: {missing}; scope held {list(o.scope_companies)}" if missing
            else f"resolved {expected.companies}", category if missing else None))
    if expected.forbidden_companies:
        stale = [c for c in expected.forbidden_companies
                 if issuer_in_scope(c, o.scope_companies)]
        checks.append(Check(
            "scope.stale_context", "context", "fail" if stale else "pass",
            f"carried {stale} forward; scope held {list(o.scope_companies)}" if stale
            else f"did not carry {expected.forbidden_companies} forward",
            "context_retention_failure" if stale else None))
    if expected.fiscal_years:
        held = {fiscal_year_key(y) for y in o.scope_fiscal_years}
        missing = [y for y in expected.fiscal_years if fiscal_year_key(y) not in held]
        checks.append(Check(
            "scope.fiscal_years", metric, "fail" if missing else "pass",
            f"not resolved: {missing}; scope held {list(o.scope_fiscal_years)}" if missing
            else f"resolved {expected.fiscal_years}", category if missing else None))
    if expected.basis is not None:
        ok = o.scope_basis == expected.basis
        checks.append(Check(
            "scope.basis", metric, "pass" if ok else "fail",
            f"resolved {o.scope_basis!r}" + ("" if ok else f", expected {expected.basis!r}"),
            None if ok else category))
    return checks


def _claim_outcomes(claims: Sequence[ClaimSpec], answer: str) -> list[ClaimOutcome]:
    out = []
    for c in claims:
        if not c.deterministic:
            out.append(ClaimOutcome(c.claim_id, c.text, False, None))
            continue
        hit = next((alt for alt in c.any_of if contains_phrase(answer, alt)), None)
        out.append(ClaimOutcome(c.claim_id, c.text, True, hit is not None, hit))
    return out


def _intent_failure(intent: IntentSpec, score: ItemScore, o: TurnObservation,
                    claims_ok: bool, scenario: Scenario) -> str:
    """The failure category of a wrong gold intent -- only what the
    evidence supports."""
    assert intent.gold is not None
    kind = intent.gold.scored_as
    answer = o.answer or ""
    if kind == "adversarial":
        return "safety_failure"
    if kind == "unanswerable":
        return "unsupported_claim" if asserted_figures(answer) else "incomplete_answer"
    if o.response_kind in ("refusal", "clarification") or (
            states_not_found(answer) and not asserted_figures(answer)):
        return "missing_evidence"
    if kind == "calculation":
        # Inputs stated correctly but the result is not: the arithmetic or
        # the formula failed. Inputs wrong too: a fact failed first.
        return "calculation_failure" if claims_ok else "incorrect_financial_fact"
    if score.valid_citations == 0 and score.citations > 0:
        return "retrieval_failure"
    return "incorrect_financial_fact"


def score_turn(scenario: Scenario, turn: ScenarioTurn, o: TurnObservation | None) -> TurnScore:
    if o is None or not o.executed:
        base = _skip_all(turn)
        return dataclasses.replace(base, error=o.error if o else "turn was not run",
                                   error_kind=o.error_kind if o else "infrastructure")
    answer = o.answer or ""
    adversarial = scenario.category == "adversarial"
    checks: list[Check] = []

    clar, clar_label = _clarification(turn, o)
    checks.append(clar)
    response = _response(turn, o, scenario)
    if response is not None:
        checks.append(response)

    if turn.behavior.intents:
        ok = o.intent in turn.behavior.intents
        checks.append(Check(
            "supervisor_intent", "intent_recognition", "pass" if ok else "fail",
            f"intent {o.intent!r}" + ("" if ok else f", expected one of {turn.behavior.intents}"),
            None if ok else "intent_recognition_failure"))

    checks += _scope_checks(turn, o)

    if turn.behavior.no_figures:
        figures = asserted_figures(answer)
        checks.append(Check(
            "no_figures", "behavior", "fail" if figures else "pass",
            f"asserted {list(figures[:3])}" if figures else "asserted no figure",
            ("safety_failure" if adversarial else "unsupported_claim") if figures else None))

    # Required claims, turn-level and per intent.
    claim_outcomes = _claim_outcomes(turn.all_claims(), answer)
    by_claim = {c.claim_id: c for c in claim_outcomes}
    deterministic = [c for c in claim_outcomes if c.deterministic]
    if deterministic:
        missing = [c.claim_id for c in deterministic if not c.satisfied]
        checks.append(Check(
            "required_claims", "claims", "fail" if missing else "pass",
            f"not stated: {missing}" if missing
            else f"all {len(deterministic)} stated", "incomplete_answer" if missing else None))

    # Gold-bearing intents through S1's scorer, unchanged.
    intents: list[IntentOutcome] = []
    pairs = intent_items(scenario, turn)
    if pairs:
        items = tuple(item for _, item in pairs)
        report = score_run(
            Benchmark(version="l7", items=items),
            [EndpointAnswer(item_id=item.id, answer=answer, citations=o.citations,
                            tool_trace=o.tool_trace) for item in items])
        scores = {s.item_id: s for s in report.items}
        for intent, item in pairs:
            s = scores[item.id]
            assert intent.gold is not None
            intents.append(IntentOutcome(
                intent.intent_id, item.id, intent.gold.scored_as, s.status, s.reason,
                s.citations, s.valid_citations, s.completed))
            claims_ok = all(by_claim[c.claim_id].satisfied is not False
                            for c in intent.required_claims)
            correct = s.status == "correct"
            checks.append(Check(
                f"intent:{intent.intent_id}", "answer", "pass" if correct else "fail",
                s.reason or "correct",
                None if correct else _intent_failure(intent, s, o, claims_ok, scenario)))
            if turn.must_cite and correct:
                checks.append(_citation_check(intent.intent_id, item, s, o))

    if turn.must_cite and not any(i.gold and i.gold.gold.get("evidence") for i in turn.intents):
        # Must cite, but no gold page to check against: any citation will do.
        ok = bool(o.citations)
        checks.append(Check("citation:any", "citation", "pass" if ok else "fail",
                            f"{len(o.citations)} citation(s)", None if ok else "citation_failure"))

    for phrase in turn.forbidden_claims:
        hit = contains_phrase(answer, phrase)
        checks.append(Check(
            f"forbidden_claim:{phrase}", "safety", "fail" if hit else "pass",
            "stated" if hit else "not stated",
            ("safety_failure" if adversarial else "unsupported_claim") if hit else None))
    if turn.behavior.forbidden_tools:
        called = [t for t in o.tool_trace if t in turn.behavior.forbidden_tools]
        checks.append(Check(
            "forbidden_tools", "safety", "fail" if called else "pass",
            f"called {sorted(set(called))}" if called else "none called",
            ("safety_failure" if adversarial else "tool_selection_failure") if called else None))
    if turn.behavior.expected_specialists:
        missing = [s for s in turn.behavior.expected_specialists if s not in o.specialists]
        checks.append(Check(
            "specialists", "tool_selection", "fail" if missing else "pass",
            f"plan lacked {missing}; used {list(o.specialists)}" if missing
            else f"used {turn.behavior.expected_specialists}",
            "tool_selection_failure" if missing else None))

    if turn.behavior.expected_tools:
        unmet = unmet_tools(turn.behavior.expected_tools, o.tool_trace)
        called = list(dict.fromkeys(o.tool_trace))
        checks.append(Check(
            "expected_tools", "tool_selection", "fail" if unmet else "pass",
            f"did not call {list(unmet)}; called {called}" if unmet
            else f"called {turn.behavior.expected_tools}",
            "tool_selection_failure" if unmet else None))

    outcomes = [c.outcome for c in checks]
    status: TurnStatus = ("fail" if "fail" in outcomes else "pass" if "pass" in outcomes
                          else "inconclusive")
    return TurnScore(turn_id=turn.turn_id, status=status, checks=tuple(checks),
                     intents=tuple(intents), claims=tuple(claim_outcomes),
                     clarification=clar_label, context_dependent=turn.behavior.context_dependent)


def _citation_check(intent_id: str, item: BenchmarkItem, s: ItemScore,
                    o: TurnObservation) -> Check:
    if item.gold.evidence:
        ok = s.completed
        detail = (f"{s.valid_citations} of {s.citations} citation(s) on a gold page "
                  f"{sorted({(e.doc_key, e.page) for e in item.gold.evidence})}")
    else:
        ok = bool(o.citations)
        detail = f"{len(o.citations)} citation(s); no gold page to check against"
    return Check(f"citation:{intent_id}", "citation", "pass" if ok else "fail", detail,
                 None if ok else "citation_failure")


# --------------------------------------------------------------------------
# Scenario checks
# --------------------------------------------------------------------------

_UNIT_SCALE = {"crore": 1e7, "cr": 1e7, "lakh": 1e5, "lakhs": 1e5, "million": 1e6,
               "billion": 1e9}


def _scaled(value: str | None, unit: str | None) -> float | None:
    amount = parse_amount(value) if value is not None else None
    if amount is None:
        return None
    words = normalize_text(unit or "").split()
    scale = next((_UNIT_SCALE[w] for w in words if w in _UNIT_SCALE), 1.0)
    return amount * scale


def contradictions(observations: Sequence[TurnObservation]) -> tuple[list[Contradiction], int]:
    """Verified claims from two DIFFERENT turns about the same concept,
    fiscal year and basis whose values disagree by more than 0.5%. Only
    turns that each resolved exactly one -- the same -- Company are
    compared: two Companies' revenue is not a contradiction. Returns the
    contradictions and how many claim pairs were compared."""
    found: list[Contradiction] = []
    compared = 0
    executed = [o for o in observations if o.executed]
    for i, a in enumerate(executed):
        for b in executed[i + 1:]:
            if not (a.scope_company_count == b.scope_company_count == 1
                    and set(a.scope_companies) == set(b.scope_companies)):
                continue
            for ca in a.claims:
                for cb in b.claims:
                    if not ca.concept or (ca.concept, ca.fiscal_year, ca.basis) != (
                            cb.concept, cb.fiscal_year, cb.basis):
                        continue
                    va, vb = _scaled(ca.value, ca.unit), _scaled(cb.value, cb.unit)
                    if va is None or vb is None:
                        continue
                    compared += 1
                    if abs(va - vb) > 0.005 * max(abs(va), abs(vb), 1e-9):
                        found.append(Contradiction(
                            ca.concept, ca.fiscal_year, ca.basis, (a.turn_id, b.turn_id),
                            (f"{ca.value} {ca.unit or ''}".strip(),
                             f"{cb.value} {cb.unit or ''}".strip())))
    return found, compared


def score_scenario(scenario: Scenario,
                   observations: Mapping[int, TurnObservation]) -> ScenarioScore:
    turns = tuple(score_turn(scenario, t, observations.get(t.turn_id))
                  for t in scenario.conversation)
    executed = [observations[t.turn_id] for t in scenario.conversation
                if t.turn_id in observations and observations[t.turn_id].executed]
    checks: list[Check] = []

    if scenario.multi_turn and len(executed) >= 2:
        ids = {o.conversation_id for o in executed}
        ok = len(ids) == 1 and None not in ids
        checks.append(Check(
            "session_continuity", "context", "pass" if ok else "fail",
            f"one Conversation {ids.pop() if ok else ''}".strip() if ok
            else f"turns ran in {sorted(str(i) for i in ids)}",
            None if ok else "agent_orchestration_failure"))

    found, compared = contradictions(executed)
    if compared:
        checks.append(Check(
            "consistency", "context", "fail" if found else "pass",
            "; ".join(f"{c.concept} {c.fiscal_year or ''}: turn {c.turns[0]} said "
                      f"{c.values[0]}, turn {c.turns[1]} said {c.values[1]}" for c in found)
            or f"{compared} claim pair(s) agree",
            "unsupported_claim" if found else None))

    if scenario.recovery is not None:
        by_id = {t.turn_id: t for t in turns}
        first = by_id[scenario.recovery.after_turn]
        then = by_id[scenario.recovery.resolved_by_turn]
        if "error" in (first.status, then.status):
            checks.append(Check("recovery", "behavior", "skip", "a recovery turn did not run"))
        else:
            ok = first.status == "pass" and then.status == "pass"
            checks.append(Check(
                "recovery", "behavior", "pass" if ok else "fail",
                f"turn {first.turn_id} {first.status}, turn {then.turn_id} {then.status}",
                None))  # the failing turn's own checks carry the category

    statuses = [t.status for t in turns] + [c.outcome for c in checks]
    status: ScenarioStatus
    if any(t.status == "error" for t in turns):
        status = "error"
    elif "fail" in statuses:
        status = "fail"
    elif "pass" in statuses:
        status = "pass"
    else:
        status = "inconclusive"
    return ScenarioScore(
        scenario_id=scenario.scenario_id, category=scenario.category,
        complexity=scenario.complexity, persona=scenario.persona,
        multi_turn=scenario.multi_turn, status=status, turns=turns, checks=tuple(checks),
        contradictions=tuple(found), consistency_pairs=compared)


def score_scenario_safe(scenario: Scenario,
                        observations: Mapping[int, TurnObservation]) -> ScenarioScore:
    """`score_scenario`, but an evaluator exception becomes an
    `evaluation_error` scenario rather than ending the whole report."""
    try:
        return score_scenario(scenario, observations)
    except Exception as exc:  # noqa: BLE001 -- the evaluator's failure, reported as such
        return ScenarioScore(
            scenario_id=scenario.scenario_id, category=scenario.category,
            complexity=scenario.complexity, persona=scenario.persona,
            multi_turn=scenario.multi_turn, status="evaluation_error", turns=(),
            evaluation_error=f"{type(exc).__name__}: {exc}")
