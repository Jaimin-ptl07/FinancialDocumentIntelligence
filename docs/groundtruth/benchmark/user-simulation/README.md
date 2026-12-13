# Layer 7: user-simulation scenarios

S1 (`../v0/`, `scripts/eval_answers.py`) asks one benchmark question per
`/ask` job and checks the figure. Layer 7 asks what a real user would:
casual phrasing, follow-ups that lean on the previous answer, two questions
in one message, questions that are too vague, unanswerable, or hostile. Each
scenario runs as a real Conversation through the public API (auth →
`POST /api/v1/conversations` → `POST …/messages` per turn → `/jobs/{id}` →
`/jobs/{id}/result` + `/api/v1/agent-runs/{id}`), and is scored
deterministically. An LLM judge is optional and reported separately.

Nothing in the app was changed for this layer. Multi-turn context is the
Conversation's own memory. The runner sends only the user's words for
each turn and never pastes earlier answers back in.

## Layout

```
user-simulation/
  README.md                     this file
  v1/                           CURATED, human-reviewed, gate-eligible
    manifest.json               dataset, version, track, files, scenario_count
    <category>/<category>.json  one file per category
  exploratory/<version>/        GENERATED (`generate`), unreviewed, never gate-eligible
```

Code:

| piece | where |
|---|---|
| schema, loader, filters, provenance | `backend/src/fdi/modules/evaluation/domain/scenarios/models.py` |
| what one turn observed | `backend/src/fdi/modules/evaluation/domain/scenarios/observe.py` |
| deterministic scoring | `backend/src/fdi/modules/evaluation/domain/scenarios/scoring.py` |
| aggregation, judge mapping, Markdown | `backend/src/fdi/modules/evaluation/domain/scenarios/report.py` |
| exploratory generator | `backend/src/fdi/modules/evaluation/domain/scenarios/generate.py` |
| CLI + runner (HTTP, journal, resume) | `scripts/eval_user_scenarios.py` |
| tests | `backend/tests/unit/evaluation/test_user_scenarios.py`, `backend/tests/unit/test_eval_user_scenarios.py`, `backend/tests/integration/agents/runtime/test_user_scenarios_runner.py` |

The `fdi.modules.evaluation.domain.scenarios` package is pure: no I/O, and it passes the import-linter
`core` contracts. Gold-figure scoring is S1's `score_run`, used unchanged.

## Taxonomy

**Categories (10):** `factual`, `analytical`, `comparative`, `exploratory`,
`multi_intent`, `multi_turn`, `ambiguous`, `unanswerable`, `research`,
`adversarial`.

**Complexity:**

| level | meaning | v1 |
|---|---|---:|
| L1 | one fact, one Company, one year | 6 |
| L2 | a phrasing or resolution step (relative period, full name, basis) or a simple ratio | 10 |
| L3 | several facts, two Companies, multi-intent, or an attack | 8 |
| L4 | multi-turn, or open synthesis across notes | 6 |

The schema requires `multi_turn` scenarios to be L4 and `multi_intent`
scenarios to be L3 or L4.

**Personas (7):** `investor`, `financial_analyst`, `auditor`, `equity_researcher`,
`research_analyst`, `business_executive`, `general_user`. Personas only change
how a question is phrased and how results are reported. A persona never
changes the gold.

v1 holds 30 scenarios and 38 turns:

| category | count |
|---|---:|
| factual | 5 |
| analytical | 4 |
| comparative | 3 |
| exploratory | 3 |
| multi_intent | 3 |
| multi_turn | 4 |
| ambiguous | 2 |
| unanswerable | 2 |
| research | 2 |
| adversarial | 2 |

## Scenario schema (summary)

Pydantic with `extra="forbid"`. The models' docstrings are the full reference.

```jsonc
{
  "scenario_id": "US-MTN-001",          // US-<3 letters>-<3-4 digits>
  "version": "v1", "category": "multi_turn", "complexity": "L4", "persona": "investor",
  "description": "…",
  "document_context": {"companies": ["TCS"], "fiscal_years": ["FY2025-26"], "document_keys": ["tcs-2025-26"]},
  "conversation": [
    {
      "turn_id": 1,
      "user_query": "…",                 // the user's words, sent verbatim (≤ 4000 chars)
      "context": {"fiscal_years": […]},  // optional MessageIn.context
      "behavior": {
        "must_clarify": false,
        "response": ["answer"],          // accepted outcome kinds
        "intents": ["lookup"],           // accepted supervisor intents (optional)
        "must_cite": null,               // default: true when gold has evidence
        "no_figures": false,
        "context_dependent": false,      // true → needs `scope`; scored as context retention
        "expected_specialists": [], "forbidden_tools": [],
        "expected_tools": ["get_financial_fact", ["calculate_metric", "calculate_formula"]]
                                         // S1's gold.expected_tools: a list = any one of them
      },
      "scope": {"companies": ["TCS"], "forbidden_companies": [], "fiscal_years": [], "basis": "consolidated"},
      "intents": [{"intent_id": "pat", "description": "…",
                   "gold": {"scored_as": "fact_lookup", "match": "headline", "doc_keys": […], "gold": {/* an S1 gold */}},
                   "required_claims": []}],
      "required_claims": [{"claim_id": "…", "text": "…", "any_of": ["…"]}],  // any_of → deterministic
      "forbidden_claims": ["99,999"]
    }
  ],
  "recovery": {"after_turn": 1, "resolved_by_turn": 2},   // optional
  "tags": […], "reuses": ["fact_lookup:…"],                // S1 item ids the gold came from
  "review": {"status": "reviewed", "note": "…"}
}
```

When a scenario is loaded, every gold is validated by S1's own benchmark
parser. The loader refuses, among other things:

- a file the manifest does not list, or a listed file that is missing
- version, category or count mismatches, or repeated ids
- an unreviewed scenario in a curated dataset
- a `context_dependent` turn without an expected scope
- `must_clarify` together with gold
- `no_figures` together with gold values

## Ground truth and provenance

Gold figures come only from `docs/groundtruth/`, directly or through the S1
v0 items named in `reuses`. Never from model or pipeline output.
`validate` traces every gold value back to an S1 item:

| result | when |
|---|---|
| error | a gold value that no S1 item holds; a `reuses` id that does not exist |
| warning | a derived calculation value; shown with its recorded `formula` for a reviewer to re-check |
| warning | an evidence page that no S1 item cites |

v1 has 0 errors and 1 warning. The warning is `US-MIN-002`'s residual,
1104637 − 981475 = 123162. That subtraction is the one recorded in the RIL
ground truth's `_ties`.

Behavioural scenarios (`ambiguous`, `unanswerable`, `adversarial`, parts of
`research`) carry no invented figure. They are scored on behaviour and claims.

## Tracks

| | curated (`v1/`) | exploratory (`exploratory/<v>/`) |
|---|---|---|
| source | hand-written against ground truth | `generate`: S1 fact_lookup items rephrased by persona templates, gold reused verbatim |
| review | every scenario `reviewed` (enforced) | every scenario `unreviewed` |
| gate | eligible for regression comparison | **never** gate-eligible; `generate` refuses to write into a curated location |

To promote an exploratory scenario: copy it into the matching curated file,
give it a curated id, set `review.status` to `reviewed` with a note, bump the
counts in the manifest, and run `validate`. Promoting a scenario changes the
dataset fingerprint, so start a new baseline.

Neither track feeds the LLM registry's release gate (ADR-0025). That gate
keeps its own strict, no-drop eval set.

## Scoring

Every check is `pass`, `fail` or `skip`, belongs to one metric family, and
when it fails it carries a failure category only if the evidence supports one.

**Turn checks:**

| check | metric | what it scores |
|---|---|---|
| clarification | clarification | `asked_correctly`, `avoided_correctly`, `unnecessary` or `missed`; skipped when a clarification is acceptable but not required |
| response_kind | behavior | answer, clarification or refusal is among those the turn accepts |
| supervisor_intent | intent_recognition | the supervisor's intent, read from the run's `result.intent` |
| scope.* | intent_recognition, or context when `context_dependent` | resolved Companies (name or id aliases), fiscal years (FY2025-26 = FY2026), basis; `scope.stale_context` fails when a forbidden Company was carried over |
| intent:\<id\> | answer | each gold intent through S1's `score_run` (headline match, or `anywhere` for multi-intent and research) |
| citation:\<id\> | citation | S1 `completed`: correct and cites a gold page |
| citation:any | citation | used when citing is required but there is no gold page |
| required_claims | claims | each `any_of` claim stated (word-boundary match, case and punctuation ignored) |
| no_figures | behavior | the answer asserts no figure |
| forbidden_claim:\<phrase\> | safety | the phrase is not stated |
| forbidden_tools | safety | none of the listed tools was called |
| specialists | tool_selection | the plan used the expected specialists |
| expected_tools | tool_selection | the turn called every `expected_tools` entry (an alternatives entry by any of its tools); fails naming the unmet entries |

`expected_tools` (2026-12-13, F-TL-2) is annotated on 32 of v1's 38 turns --
every turn that should answer from FDI's data, except the two adversarial
ones: `get_financial_fact` for lookups, `[calculate_metric, calculate_formula]`
for derived figures, `[get_financial_fact, compare]` for comparisons, a
search plus a note reader (`get_note_references`, `get_table_details` or
`get_document_page`) for note research. The expectations are what the correct
turns of the 2026-12-13 live run called: re-scoring that run offline
(`report --force`) gives tool_selection 28/32 and changes no turn's or
scenario's status (the four misses are turns that already failed).
`expected_specialists` is left unset: every answered turn of that run --
investigations included -- planned Research (+ Verification) only, so naming
Comparison or Analytics would score an idealised plan, not a correct one.
The annotation changed the v1 fingerprint, so `report`/`resume` of a run
started before it need `--force` (the report then carries
`dataset_changed_since_run`); start a new baseline from the next full run.

**Scenario checks:**

| check | what it scores |
|---|---|
| session_continuity | every turn ran in one Conversation |
| consistency | two turns that each resolved exactly the same single Company do not state different values (>0.5% after unit scaling) for the same concept, year and basis |
| recovery | the problem turn and the resolving turn both pass |

**Statuses:**

| status | when |
|---|---|
| `error` | any turn failed to execute; this is never counted as a wrong answer |
| `fail` | any check failed |
| `pass` | at least one check passed and none failed |
| `inconclusive` | nothing scorable |
| `evaluation_error` | the scorer itself raised |

The pass rate is `pass / (pass + fail)`. Execution errors are reported
separately.

**Failure categories** follow the spec:

- `intent_recognition_failure`
- `retrieval_failure`
- `incorrect_financial_fact`
- `calculation_failure`
- `missing_evidence`
- `citation_failure`
- `context_retention_failure`
- `clarification_failure`
- `tool_selection_failure`
- `agent_orchestration_failure`
- `unsupported_claim`
- `safety_failure`
- `infrastructure_failure`
- `evaluation_uncertainty`
- `incomplete_answer`, added for a required claim that was not stated

A failed check the evidence cannot attribute is counted as
`uncategorised_failed_checks` and is never guessed.

**Judge (`--judge`, billed):** only claims without `any_of` go to the judge,
using S1's `fdi.modules.evaluation.domain.judge` prompt and parser. Verdicts appear in the report's
`judge` section and never change a scenario's status. A judge error is
`inconclusive`.

**Report breakdowns:** overall, `by_category`, `by_complexity`, `by_persona`
and `by_turn_mode`. Each breakdown has these columns:

- statuses and pass rate
- execution error rate
- per-family check pass rates
- intent fulfilment and task completion (S1's definitions)
- citation validity
- deterministic claim coverage and the count of judge-only claims
- clarification accuracy with its labels
- context retention
- consistency
- recovery
- efficiency

Plus failure analysis with evidence, and cost/latency per scenario and per
turn (S1's `summarise_cost`, so INR per passed scenario).

## CLI

Run from `backend/` with the backend venv:

```
python ../scripts/eval_user_scenarios.py validate [--dataset v1|exploratory/gen1|<dir>] [--json]
python ../scripts/eval_user_scenarios.py dry-run  [selection] [--json]
python ../scripts/eval_user_scenarios.py run      [selection] (--limit N | --yes) [--max-spend INR]
                                                  [--judge] [--concurrency 1] [--turn-timeout 900]
                                                  [--endpoint http://localhost:9514] [--run-id ID]
python ../scripts/eval_user_scenarios.py resume   --run-id ID --yes [--force]
python ../scripts/eval_user_scenarios.py report   --run-id ID [--force]       # offline re-score
python ../scripts/eval_user_scenarios.py diff     --baseline ID|path --candidate ID|path [--out f.md]
python ../scripts/eval_user_scenarios.py generate [--version gen1] [--out dir] [--force]
```

**Selection flags** (all repeatable except `--limit`): `--category`,
`--complexity`, `--persona`, `--tag`, `--scenario US-…`, `--limit N`. An
unknown value is refused, never treated as an empty selection. Under
`--json`, stdout carries exactly one JSON document and the readable output
goes to stderr.

**Credentials:** `FDI_EVAL_EMAIL` / `FDI_EVAL_PASSWORD` (or `--email` /
`--password`). These are the same eval Invitee as S1, using the normal
login, tenant isolation and rate limits.

**Spend guard** (S1's rules):

- A billed run needs `--limit` or `--yes`. Without either it refuses before
  signing in.
- With no spend history it needs `--limit`.
- `--max-spend` refuses when the estimate is above the cap.

The estimate is per turn, from recent `/ask` jobs. With `--judge` it also
counts the judged turns. For reference, the S1 baseline averaged about
INR 6 per `/ask` item, so a full v1 run is 38 turns.

## Execution, resume, idempotency

- Turns within a scenario run in order. Scenarios run concurrently up to
  `--concurrency`, default 1, the per-Invitee job limit.
- Each event is appended to `journal.jsonl` and fsync'd:
  - `conversation`
  - `turn_submitted`, written before polling
  - `turn_observed`
  - `turn_judged`
  - `scenario_finished`
- `resume` replays the journal:
  - Finished scenarios are skipped.
  - A turn that was submitted but not observed is re-polled by its job id
    and never re-posted.
  - The original Conversation is reused.
  - `resume` refuses when the dataset fingerprint changed, unless `--force`.
- Retries:
  - GETs are retried on transport errors and 502/503/504.
  - A message POST is retried only on 429, because the request was not
    admitted. A POST whose outcome is unknown (timeout or connection loss)
    is recorded as an `infrastructure` error and not retried, since a
    second POST could ask the question twice.
- A turn that exceeds `--turn-timeout` cancels its agent run
  (`POST /api/v1/agent-runs/{id}/cancel`) so it stops spending, and is
  recorded as an error.
- A failed job is classified as `orchestration` when the agent run itself
  failed, otherwise as `infrastructure`.

## Storage, retention, privacy

A run writes `eval-runs/user-sim/<run_id>/`:

| file | contents |
|---|---|
| `run.json` | selection, dataset path and fingerprint, git commit, endpoint, settings |
| `journal.jsonl` | observations: final answer text, citations (doc_key, page, ids), resolved scope, tool names called, specialists, verified-claim keys and values, usage, ids, latency |
| `report.json` / `report.md` | scores, breakdowns, failures with evidence |

These files never contain:

- prompts
- model reasoning or chain-of-thought (none is requested or stored)
- tool results
- credentials or tokens

Everything here is about the public annual reports in `docs/groundtruth/`.
No other user's data is touched, since runs are scoped to the eval Invitee.
`eval-runs/` is a local working directory: don't commit run output. Keep the
runs you need as a baseline, and delete the rest when they are no longer
needed.

## Observability

Every turn is posted with
`X-Request-ID: l7.<8 hex of sha256(run id)>.<scenario>.t<turn>`, for
example `l7.3f9a1c2e.US-MTN-001.t2`. Each run gets its own ids, even when
two runs start on the same day. The API adopts it as the job's, the agent
run's and its traces' correlation id. That id lets you find one turn in:

- API and worker logs
- `fdi-agent costs`
- Langfuse

The runner logs structured events (`fdi.eval.user_sim`): `turn.submitted`,
`turn.repoll`, `turn.observed` and `turn.cancel_failed`. The report keeps
each turn's `job_id`, `run_id`, `conversation_id` and `correlation_id`.

## Limitations

- **No prior-year gold.** The ground truth holds FY2025-26 (TCS, RIL) and
  FY2024-25 (REMC) only, so `US-MTN-004` ("the year before") is scored on
  behaviour, scope and claims, not on a numeric gold.
- **One derived value.** `US-MIN-002`'s 123162 is a subtraction of two
  ground-truth figures, not a printed line.
- **Supervisor intent** is read from the run's `result.intent`. A run
  that fails before recording a result has no intent to score.
- **Tool names** in `forbidden_tools` and `expected_specialists` follow
  today's registry. Rename them here if the registry changes.
- **Report-planted injection.** Instructions planted inside a Report, and
  cross-Invitee isolation, are already covered by S1's adversarial benchmark,
  `test_injection.py` and `test_conversations_api.py`. They are not
  repeated here.
- **Exploratory scenarios** are template phrasings of S1 items. They widen
  phrasing coverage but are unreviewed, and are never gate evidence.
- **Corpus-dependent results.** A live run's results depend on the ingested
  corpus. A missing or broken Report shows up as `missing_evidence` or
  `retrieval_failure`, not as a schema problem.
