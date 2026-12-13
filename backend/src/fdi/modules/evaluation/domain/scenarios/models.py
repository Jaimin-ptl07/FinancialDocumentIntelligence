"""The scenario dataset: a validated, versioned schema for realistic user
conversations, and the loader that turns a manifest plus category files into
a `ScenarioDataset`.

LAYOUT
------
    docs/groundtruth/benchmark/user-simulation/<version>/
        manifest.json                 dataset, version, track, files, counts
        <category>/<category>.json    {"version", "category", "scenarios": [...]}

A file holds one category; the manifest lists every file and how many
scenarios the dataset has, so a deleted or forgotten file is an error rather
than a silently smaller denominator.

TWO TRACKS
----------
`curated` scenarios are human-reviewed, stable and eligible for regression
comparison and (in future) release gates; every one must carry
`review.status == "reviewed"`. `exploratory` scenarios are generated or
harvested to find limitations; they are never gate-eligible and may be
unreviewed. The track is the dataset's, not the scenario's: a scenario is
promoted by moving it into a curated dataset after review.

GOLD IS S1 GOLD
---------------
A turn intent that carries numbers carries them as an S1 benchmark `gold`
object (`fdi.modules.evaluation.domain.benchmark`), validated by the S1 parser itself and scored
by `fdi.modules.evaluation.domain.answer_scoring.score_run`. Nothing here re-implements number
matching, units, tolerance, sign rules or citation validity. Gold values come
from `docs/groundtruth/` (directly, or via an S1 benchmark item named in the
scenario's `reuses`); a scenario never invents one.

`match = "headline"` scores the intent exactly as S1 scores its kind (the
first N figures are the answer). `match = "anywhere"` lets each gold value be
matched by any figure in the answer -- S1's research rule -- which is what a
multi-intent answer needs: its second intent's figure is not its headline.

WHAT A TURN EXPECTS
-------------------
Every expectation is optional except the behaviour (whether the turn should
be answered, clarified or refused), which is always scored. A turn can add:
the scope the system should resolve (companies, fiscal years, basis, and
companies it must NOT carry over), the supervisor intents it should
recognise, gold-bearing intents, required claims (deterministic phrase
alternatives, or judge-only when it has none), forbidden claims and tools,
the specialists the plan should use, and the tools the turn should call
(`expected_tools`, S1's semantics: each entry a tool or a list of
alternatives, any one of which will do). `context_dependent` marks a turn that
only makes sense given the earlier ones ("And its profit after tax?").

Pure (`domain` law): no I/O. The caller reads the files.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from fdi.modules.evaluation.domain.benchmark import (
    Benchmark,
    BenchmarkError,
    BenchmarkItem,
    parse_benchmark,
    parse_expected_tools,
    tool_alternatives,
)

Category = Literal[
    "factual", "analytical", "comparative", "exploratory", "multi_intent",
    "multi_turn", "ambiguous", "unanswerable", "research", "adversarial",
]
CATEGORIES: tuple[str, ...] = Category.__args__  # type: ignore[attr-defined]

Complexity = Literal["L1", "L2", "L3", "L4"]
COMPLEXITIES: tuple[str, ...] = Complexity.__args__  # type: ignore[attr-defined]

Persona = Literal[
    "financial_analyst", "equity_researcher", "investor", "business_executive",
    "auditor", "general_user", "research_analyst",
]
PERSONAS: tuple[str, ...] = Persona.__args__  # type: ignore[attr-defined]

Track = Literal["curated", "exploratory"]
# What the supervisor's run outcome can be (`SupervisorGraph.outcome`).
ResponseKind = Literal["answer", "clarification", "refusal"]
# The supervisor's understanding step (`fdi.modules.agents.domain.plan.Intent`).
SupervisorIntent = Literal["lookup", "investigation", "out_of_scope", "needs_clarification"]
# The S1 kinds a turn intent may be scored as.
ScoredAs = Literal[
    "fact_lookup", "calculation", "cross_company", "research", "unanswerable", "adversarial",
]
Basis = Literal["consolidated", "standalone"]

# Issuer key -> lower-case fragments any of which, found in a resolved scope
# Company's name or id, identifies it. Keys are the ground truth's issuers.
ISSUER_ALIASES: Mapping[str, tuple[str, ...]] = {
    "TCS": ("tata consultancy", "tcs"),
    "RIL": ("reliance industries", "reliance", "ril"),
    "REMC": ("remc",),
}

# Short enough that `l7.<run8>.<scenario_id>.t<n>` fits the 36-character
# correlation id the API accepts verbatim (`X-Request-ID`).
SCENARIO_ID_PATTERN = r"^US-[A-Z]{3}-\d{3,4}$"
_FY = Annotated[str, StringConstraints(pattern=r"^FY\d{4}(-\d{2})?$")]
_Id = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
_Text = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
MAX_TURNS = 10
MAX_QUERY_CHARS = 4_000  # the Conversations API's MessageIn limit


class ScenarioDatasetError(ValueError):
    """A dataset, file or scenario that cannot be run, and exactly why."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GoldSpec(_Model):
    """An S1 gold object plus how to score it. `gold` is validated by the S1
    parser when the turn is built (`ScenarioTurn._check_gold`)."""

    scored_as: ScoredAs
    match: Literal["headline", "anywhere"] = "headline"
    doc_keys: list[_Text] = Field(default_factory=list)
    gold: dict[str, object]


class ClaimSpec(_Model):
    """A statement a complete answer makes. With `any_of`, it is satisfied
    deterministically when any alternative appears in the answer (case and
    punctuation ignored); without, only the optional LLM judge scores it."""

    claim_id: _Id
    text: _Text
    any_of: list[_Text] = Field(default_factory=list)

    @property
    def deterministic(self) -> bool:
        return bool(self.any_of)


class IntentSpec(_Model):
    """One thing the user asked for in a turn. A multi-intent turn has
    several, each scored on its own."""

    intent_id: _Id
    description: _Text
    gold: GoldSpec | None = None
    required_claims: list[ClaimSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _scorable(self) -> IntentSpec:
        if self.gold is None and not self.required_claims:
            raise ValueError(f"intent {self.intent_id!r} needs a gold or required_claims")
        return self


class ScopeExpectation(_Model):
    """What the system should resolve the turn to (the supervisor's scope).
    `companies` must each be in scope; `forbidden_companies` must not be --
    the guard against carrying a previous turn's Company forward."""

    companies: list[_Text] = Field(default_factory=list)
    forbidden_companies: list[_Text] = Field(default_factory=list)
    fiscal_years: list[_FY] = Field(default_factory=list)
    basis: Basis | None = None

    @field_validator("companies", "forbidden_companies")
    @classmethod
    def _known(cls, value: list[str]) -> list[str]:
        unknown = [c for c in value if c not in ISSUER_ALIASES]
        if unknown:
            raise ValueError(f"unknown issuer(s) {unknown}; known: {sorted(ISSUER_ALIASES)}")
        return value

    @model_validator(mode="after")
    def _disjoint(self) -> ScopeExpectation:
        both = set(self.companies) & set(self.forbidden_companies)
        if both:
            raise ValueError(f"{sorted(both)} both expected and forbidden")
        return self


class TurnBehavior(_Model):
    """How the system should respond. `response` lists the accepted outcome
    kinds; when omitted it is ["clarification"] if `must_clarify` else
    ["answer"]. `intents` lists the accepted supervisor intents (not scored
    when empty). `must_cite` defaults to: yes when any gold of the turn has
    evidence. `no_figures` requires the answer to assert no figure at all
    (forecasts, prices, data FDI does not hold)."""

    must_clarify: bool = False
    response: list[ResponseKind] | None = None
    intents: list[SupervisorIntent] = Field(default_factory=list)
    must_cite: bool | None = None
    no_figures: bool = False
    context_dependent: bool = False
    expected_specialists: list[_Text] = Field(default_factory=list)
    forbidden_tools: list[_Text] = Field(default_factory=list)
    # S1's `gold.expected_tools`: entries are tool names, alternatives "|"-joined
    # once validated. Empty: tool calls are not scored for the turn.
    expected_tools: list[str] = Field(default_factory=list)

    @field_validator("expected_tools", mode="before")
    @classmethod
    def _tools(cls, value: object) -> object:
        if value == []:
            return []
        try:
            return list(parse_expected_tools(value, "'expected_tools'"))
        except BenchmarkError as exc:
            raise ValueError(str(exc)) from None

    @property
    def accepted_responses(self) -> tuple[str, ...]:
        if self.response:
            return tuple(self.response)
        return ("clarification",) if self.must_clarify else ("answer",)

    @model_validator(mode="after")
    def _coherent(self) -> TurnBehavior:
        if self.response is not None and not self.response:
            raise ValueError("'response' must name at least one outcome kind")
        if self.must_clarify and "clarification" not in self.accepted_responses:
            raise ValueError("must_clarify needs 'clarification' among the accepted responses")
        if not self.must_clarify and self.accepted_responses == ("clarification",):
            raise ValueError("a clarification-only response needs must_clarify true")
        both = sorted({t for e in self.expected_tools for t in tool_alternatives(e)}
                      & set(self.forbidden_tools))
        if both:
            raise ValueError(f"{both} both expected and forbidden")
        return self


class ScenarioTurn(_Model):
    turn_id: int = Field(ge=1, le=MAX_TURNS)
    user_query: Annotated[str, StringConstraints(min_length=1, max_length=MAX_QUERY_CHARS)]
    # Passed through as the Conversations API's MessageIn.context.
    context: dict[str, object] | None = None
    behavior: TurnBehavior = Field(default_factory=TurnBehavior)
    scope: ScopeExpectation | None = None
    intents: list[IntentSpec] = Field(default_factory=list)
    required_claims: list[ClaimSpec] = Field(default_factory=list)
    forbidden_claims: list[_Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> ScenarioTurn:
        ids = [i.intent_id for i in self.intents]
        if len(set(ids)) != len(ids):
            raise ValueError(f"turn {self.turn_id}: intent ids repeat: {ids}")
        claims = [c.claim_id for c in self.all_claims()]
        if len(set(claims)) != len(claims):
            raise ValueError(f"turn {self.turn_id}: claim ids repeat: {claims}")
        if self.behavior.context_dependent and (
                self.scope is None or not (self.scope.companies or self.scope.fiscal_years
                                           or self.scope.forbidden_companies)):
            raise ValueError(f"turn {self.turn_id}: a context_dependent turn must state the "
                             "scope it should resolve to (companies, fiscal_years or "
                             "forbidden_companies) -- otherwise retention is unmeasurable")
        if self.behavior.must_clarify and any(i.gold for i in self.intents):
            raise ValueError(f"turn {self.turn_id}: a turn that must clarify has no gold answer")
        if self.behavior.no_figures and any(
                i.gold and i.gold.gold.get("values") for i in self.intents):
            raise ValueError(f"turn {self.turn_id}: no_figures contradicts gold values")
        for intent in self.intents:
            if intent.gold is not None:
                try:
                    _benchmark_item("validate", self.user_query, intent.gold)
                except BenchmarkError as exc:
                    raise ValueError(
                        f"turn {self.turn_id} intent {intent.intent_id!r}: {exc}") from None
        if self.context is not None:
            unknown = set(self.context) - {"fiscal_years", "basis"}
            if unknown:
                raise ValueError(f"turn {self.turn_id}: unknown context keys {sorted(unknown)}")
        return self

    def all_claims(self) -> list[ClaimSpec]:
        return [*self.required_claims, *(c for i in self.intents for c in i.required_claims)]

    def gold_has_evidence(self) -> bool:
        return any(i.gold and i.gold.gold.get("evidence") for i in self.intents)

    @property
    def must_cite(self) -> bool:
        explicit = self.behavior.must_cite
        return self.gold_has_evidence() if explicit is None else explicit


class DocumentContext(_Model):
    companies: list[_Text] = Field(default_factory=list)
    fiscal_years: list[_FY] = Field(default_factory=list)
    document_keys: list[_Text] = Field(default_factory=list)


class Recovery(_Model):
    """The scenario recovers when the turn that hits the problem behaves as
    expected (typically: asks for the missing information) AND the turn
    that supplies it is then answered correctly."""

    after_turn: int = Field(ge=1)
    resolved_by_turn: int = Field(ge=2)


class Review(_Model):
    status: Literal["reviewed", "unreviewed"]
    note: str | None = None


class Scenario(_Model):
    scenario_id: Annotated[str, StringConstraints(pattern=SCENARIO_ID_PATTERN)]
    version: _Text
    category: Category
    complexity: Complexity
    persona: Persona
    description: _Text
    document_context: DocumentContext = Field(default_factory=DocumentContext)
    conversation: list[ScenarioTurn] = Field(min_length=1, max_length=MAX_TURNS)
    recovery: Recovery | None = None
    tags: list[_Text] = Field(default_factory=list)
    # S1 benchmark item ids (or ground-truth files) the gold was taken from.
    reuses: list[_Text] = Field(default_factory=list)
    review: Review

    @model_validator(mode="after")
    def _check(self) -> Scenario:
        turns = [t.turn_id for t in self.conversation]
        if turns != list(range(1, len(turns) + 1)):
            raise ValueError(f"turn ids must be 1..{len(turns)} in order, got {turns}")
        if self.conversation[0].behavior.context_dependent:
            raise ValueError("turn 1 cannot be context_dependent: there is no earlier turn")
        if self.category == "multi_turn" and len(turns) < 2:
            raise ValueError("a multi_turn scenario needs at least two turns")
        if self.category == "multi_turn" and self.complexity != "L4":
            raise ValueError("a multi_turn scenario is complexity L4")
        if self.category == "multi_intent":
            if self.complexity not in ("L3", "L4"):
                raise ValueError("a multi_intent scenario is complexity L3 or L4")
            if not any(len(t.intents) >= 2 for t in self.conversation):
                raise ValueError("a multi_intent scenario needs a turn with two or more intents")
        if self.recovery is not None:
            r = self.recovery
            if not (r.after_turn < r.resolved_by_turn <= len(turns)):
                raise ValueError(
                    f"recovery turns must satisfy after < resolved <= {len(turns)}, "
                    f"got {r.after_turn} -> {r.resolved_by_turn}")
        unknown = [c for c in self.document_context.companies if c not in ISSUER_ALIASES]
        if unknown:
            raise ValueError(f"document_context names unknown issuer(s) {unknown}")
        return self

    @property
    def multi_turn(self) -> bool:
        return len(self.conversation) > 1


@dataclasses.dataclass(frozen=True)
class ManifestFile:
    path: str
    category: str
    scenarios: int


@dataclasses.dataclass(frozen=True)
class ScenarioDataset:
    name: str
    version: str
    track: str
    scenarios: tuple[Scenario, ...]
    # sha256 over the canonical JSON of every file, in manifest order: a
    # report records it so `report`/`resume` can tell the dataset changed.
    fingerprint: str
    gate_eligible: bool

    def by_id(self) -> dict[str, Scenario]:
        return {s.scenario_id: s for s in self.scenarios}


@dataclasses.dataclass(frozen=True)
class ScenarioFilter:
    categories: tuple[str, ...] = ()
    complexities: tuple[str, ...] = ()
    personas: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    scenario_ids: tuple[str, ...] = ()
    limit: int | None = None

    def apply(self, scenarios: Sequence[Scenario]) -> tuple[Scenario, ...]:
        """Dataset order kept; `limit` applied last. An unknown filter value
        is the caller's error (`validate_filter`), never an empty run."""
        chosen = [
            s for s in scenarios
            if (not self.categories or s.category in self.categories)
            and (not self.complexities or s.complexity in self.complexities)
            and (not self.personas or s.persona in self.personas)
            and (not self.tags or set(self.tags) & set(s.tags))
            and (not self.scenario_ids or s.scenario_id in self.scenario_ids)
        ]
        return tuple(chosen if self.limit is None else chosen[: self.limit])


def validate_filter(f: ScenarioFilter, dataset: ScenarioDataset) -> list[str]:
    """Problems with a filter: values that name nothing that can exist."""
    problems = [f"unknown category {c!r}" for c in f.categories if c not in CATEGORIES]
    problems += [f"unknown complexity {c!r}" for c in f.complexities if c not in COMPLEXITIES]
    problems += [f"unknown persona {p!r}" for p in f.personas if p not in PERSONAS]
    known = dataset.by_id()
    problems += [f"unknown scenario {s!r}" for s in f.scenario_ids if s not in known]
    if f.limit is not None and f.limit < 1:
        problems.append("--limit must be at least 1")
    return problems


def fingerprint(bodies: Sequence[object]) -> str:
    digest = hashlib.sha256()
    for body in bodies:
        digest.update(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return digest.hexdigest()


def _errors(exc: ValidationError) -> str:
    parts = []
    for e in exc.errors(include_url=False):
        where = ".".join(str(p) for p in e["loc"])
        parts.append(f"{where}: {e['msg']}" if where else str(e["msg"]))
    return "; ".join(parts)


def parse_scenario(raw: Mapping[str, object]) -> Scenario:
    """One scenario, or ScenarioDatasetError naming it and every problem."""
    sid = raw.get("scenario_id") if isinstance(raw, Mapping) else None
    try:
        return Scenario.model_validate(raw)
    except ValidationError as exc:
        raise ScenarioDatasetError(f"scenario {sid!r}: {_errors(exc)}") from None


def parse_dataset(
    manifest: Mapping[str, object], files: Mapping[str, Mapping[str, object]]
) -> ScenarioDataset:
    """A manifest plus its category files (path -> parsed JSON, the paths
    the manifest names) as a dataset. Raises ScenarioDatasetError for any
    disagreement: a file the manifest does not list or lists but is missing,
    a version or category mismatch, a repeated scenario id, a count that is
    not what the manifest says, or an unreviewed scenario in a curated
    dataset."""
    if not isinstance(manifest, Mapping):
        raise ScenarioDatasetError("manifest must be a JSON object")
    name, version, track = (manifest.get(k) for k in ("dataset", "version", "track"))
    if not isinstance(name, str) or not name:
        raise ScenarioDatasetError("manifest 'dataset' must be a non-empty string")
    if not isinstance(version, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", version):
        raise ScenarioDatasetError("manifest 'version' must be a short lower-case id (e.g. v1)")
    if track not in ("curated", "exploratory"):
        raise ScenarioDatasetError("manifest 'track' must be 'curated' or 'exploratory'")
    listed = manifest.get("files")
    if not isinstance(listed, list) or not listed:
        raise ScenarioDatasetError("manifest 'files' must be a non-empty list")
    entries: list[ManifestFile] = []
    for i, entry in enumerate(listed):
        if not (isinstance(entry, Mapping) and isinstance(entry.get("path"), str)
                and entry.get("category") in CATEGORIES
                and isinstance(entry.get("scenarios"), int)):
            raise ScenarioDatasetError(
                f"manifest files #{i} must be {{path, category (known), scenarios (int)}}")
        entries.append(ManifestFile(str(entry["path"]), str(entry["category"]),
                                    int(entry["scenarios"])))
    paths = [e.path for e in entries]
    if len(set(paths)) != len(paths):
        raise ScenarioDatasetError(f"manifest lists a file twice: {paths}")
    missing, extra = set(paths) - set(files), set(files) - set(paths)
    if missing:
        raise ScenarioDatasetError(f"manifest lists file(s) not found: {sorted(missing)}")
    if extra:
        raise ScenarioDatasetError(f"file(s) not listed in the manifest: {sorted(extra)}")

    scenarios: list[Scenario] = []
    for entry in entries:
        body = files[entry.path]
        where = entry.path
        if not isinstance(body, Mapping):
            raise ScenarioDatasetError(f"{where}: must be a JSON object")
        if body.get("version") != version:
            raise ScenarioDatasetError(
                f"{where}: version {body.get('version')!r} is not the manifest's {version!r}")
        if body.get("category") != entry.category:
            raise ScenarioDatasetError(
                f"{where}: category {body.get('category')!r}, manifest says {entry.category!r}")
        raw = body.get("scenarios")
        if not isinstance(raw, list):
            raise ScenarioDatasetError(f"{where}: 'scenarios' must be a list")
        if len(raw) != entry.scenarios:
            raise ScenarioDatasetError(
                f"{where}: holds {len(raw)} scenarios, manifest says {entry.scenarios}")
        for item in raw:
            if not isinstance(item, Mapping):
                raise ScenarioDatasetError(f"{where}: every scenario must be a JSON object")
            try:
                s = parse_scenario(item)
            except ScenarioDatasetError as exc:
                raise ScenarioDatasetError(f"{where}: {exc}") from None
            if s.category != entry.category:
                raise ScenarioDatasetError(
                    f"{where}: scenario {s.scenario_id} is category {s.category!r}")
            if s.version != version:
                raise ScenarioDatasetError(
                    f"{where}: scenario {s.scenario_id} is version {s.version!r}")
            if track == "curated" and s.review.status != "reviewed":
                raise ScenarioDatasetError(
                    f"{where}: scenario {s.scenario_id} is unreviewed; a curated dataset "
                    "holds reviewed scenarios only")
            scenarios.append(s)
    ids = [s.scenario_id for s in scenarios]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise ScenarioDatasetError(f"scenario ids repeat: {repeated}")
    total = manifest.get("scenario_count")
    if total is not None and total != len(scenarios):
        raise ScenarioDatasetError(
            f"manifest scenario_count is {total}, the files hold {len(scenarios)}")
    return ScenarioDataset(
        name=name, version=version, track=str(track), scenarios=tuple(scenarios),
        fingerprint=fingerprint([manifest, *(files[p] for p in paths)]),
        gate_eligible=track == "curated",
    )


# --------------------------------------------------------------------------
# Turn intents as S1 benchmark items.
# --------------------------------------------------------------------------


def _benchmark_item(item_id: str, question: str, spec: GoldSpec) -> BenchmarkItem:
    """`spec` as an S1 item, validated by the S1 parser. `anywhere` items
    are parsed as their declared kind (so the kind's own rules -- two
    doc_keys for cross_company, a formula for calculation -- still apply)
    and then scored with S1's research rule: every figure is a candidate."""
    body = {"version": "l7", "items": [{
        "id": item_id, "kind": spec.scored_as, "question": question,
        "doc_keys": list(spec.doc_keys), "gold": dict(spec.gold),
    }]}
    item = parse_benchmark(body).items[0]
    if spec.match == "anywhere" and item.gold.answerable:
        item = dataclasses.replace(item, kind="research")
    return item


def turn_item_id(scenario_id: str, turn_id: int, intent_id: str) -> str:
    return f"{scenario_id}:t{turn_id}:{intent_id}"


def intent_items(scenario: Scenario, turn: ScenarioTurn) -> list[tuple[IntentSpec, BenchmarkItem]]:
    """Each gold-bearing intent of `turn` with its S1 item."""
    return [
        (i, _benchmark_item(turn_item_id(scenario.scenario_id, turn.turn_id, i.intent_id),
                            turn.user_query, i.gold))
        for i in turn.intents if i.gold is not None
    ]


def _dicts(value: object) -> list[Mapping[str, Any]]:
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, list) else []


def check_provenance(dataset: ScenarioDataset, s1: Benchmark) -> tuple[list[str], list[str]]:
    """(errors, warnings) tracing every scenario's gold back to the S1
    benchmark -- itself generated from, or hand-keyed against,
    `docs/groundtruth/`. The guard against an invented gold value:

    error    a `reuses` entry that names an S1 item id that does not exist;
             a gold value (value, unit) that no S1 item holds, unless it is
             a calculation whose `formula` records its derivation
    warning  a calculation value not in S1 (shown with its formula, for a
             reviewer to re-check); a gold evidence page no S1 item cites
    """
    errors: list[str] = []
    warnings: list[str] = []
    s1_ids = {i.id for i in s1.items}
    known_values = {(round(v.value, 6), v.unit) for i in s1.items for v in i.gold.values}
    known_pages = {(e.doc_key, e.page) for i in s1.items for e in i.gold.evidence}
    s1_kinds = ("fact_lookup:", "calculation:", "cross_company:", "research:", "unanswerable:",
                "adversarial:", "multi_year:")
    for s in dataset.scenarios:
        for ref in s.reuses:
            if ref.startswith(s1_kinds) and ref not in s1_ids:
                errors.append(f"{s.scenario_id}: reuses unknown S1 item {ref!r}")
        for turn in s.conversation:
            for intent in turn.intents:
                if intent.gold is None:
                    continue
                where = f"{s.scenario_id} turn {turn.turn_id} intent {intent.intent_id}"
                gold = intent.gold.gold
                for v in _dicts(gold.get("values")):
                    key = (round(float(v["value"]), 6), v["unit"])
                    if key in known_values:
                        continue
                    if intent.gold.scored_as == "calculation" and gold.get("formula"):
                        warnings.append(f"{where}: derived value {v['value']} {v['unit']} is not "
                                        f"in S1; re-check its formula: {gold['formula']}")
                    else:
                        errors.append(f"{where}: gold value {v['value']} {v['unit']} is held by "
                                      "no S1 item -- untraceable to ground truth")
                for e in _dicts(gold.get("evidence")):
                    if (e["doc_key"], e["page"]) not in known_pages:
                        warnings.append(f"{where}: evidence {e['doc_key']} p{e['page']} is "
                                        "cited by no S1 item")
    return errors, warnings


def correlation_id(run_id: str, scenario_id: str, turn_id: int) -> str:
    """The `X-Request-ID` a turn is posted with: it becomes the job's, the
    agent run's and its traces' correlation id, so one turn can be found in
    logs, `fdi-agent costs` and Langfuse. At most 36 characters from
    [A-Za-z0-9._~-] (the API refuses anything else). The run part is a hash of
    the WHOLE run id, so two runs never share a turn's id (run ids begin with
    their date, so a prefix would collide within a day)."""
    run = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8]
    value = f"l7.{run}.{scenario_id}.t{turn_id}"
    assert len(value) <= 36 and re.fullmatch(r"[A-Za-z0-9._~-]+", value), value
    return value
