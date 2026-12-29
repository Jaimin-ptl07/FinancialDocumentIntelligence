# Ground truth — the corpus every gate is measured against

This directory holds hand-keyed truth read directly off the issuers' PDFs. It is
the denominator of every recall and precision number this project quotes.
Nothing in it is generated from pipeline output; a value that came out of the
pipeline would score the pipeline against itself.

**Status: partially keyed — every issuer's profit and loss, plus TCS's
consolidated balance sheet. Face level only.**

| File | Tags |
|---|---|
| `TCS-FY2025-26-consolidated-profit_and_loss.json` | 11 |
| `TCS-FY2025-26-standalone-profit_and_loss.json` | 11 |
| `TCS-FY2025-26-consolidated-{assets,liabilities,equity}.json` | 7 / 6 / 1 |
| `RIL-FY2025-26-consolidated-profit_and_loss.json` | 12 |
| `REMC-FY2024-25-unknown-profit_and_loss.json` | 9 |

Still outstanding: TCS standalone balance sheet, all cash flows, RIL's and
REMC's balance sheets, and the **note-level detail for everything**. Until those
land there is **no full baseline** and no accuracy claim should be made.

## Sign conventions are issuer-dependent, and stay that way

REMC prints Current Tax **in brackets** (a deduction from PBT); TCS prints the
same concept **positive** and subtracts the total separately. Keyed as printed,
`CT` therefore carries opposite signs across two issuers.

That is correct for scoring an *extractor* — it must read what is on the page.
Normalising it is the reasoning layer's job, not the truth set's. Do not
"fix" one issuer to match the other.

## A disclosed nil is not the same as an absent line

REMC discloses Other Comprehensive Income as an explicit `-`. Whether that
should score as `0.0` or as absent is an open design question, so `OTCI` is in
neither list for REMC. Prejudging it here would bake the answer into the truth
set, where nothing downstream could detect it.

## How these were read

`pdftotext -table`, which reconstructs rows from the PDF's own text layer. This
is deliberately a *different* extractor from the pipeline's Azure Document
Intelligence, so the truth set is a genuine second opinion rather than a
restatement of what the pipeline already believes.

`pdftotext -layout` was tried and **rejected**: on a wrapped-label statement it
decouples labels from values vertically, so "Revenue from operations" lines up
against the row below it. It produces confident, wrong numbers. Use `-table`.

Every subtotal was re-derived by hand before the file was written.

## Issuer naming — read before keying the third report

The third report is **REMC Limited**, a joint venture of Indian Railways and
RITES Limited. It is **not** RITES. Earlier work in this repo called it "RITES"
and its `doc_key` is still `rites-2024-25`. Ground truth uses the real entity
name, so scoring must map issuer → `doc_key` explicitly:

| Ground-truth issuer | `doc_key` |
|---|---|
| TCS | `tcs-2025-26` |
| RIL | `ril-2025-26` |
| REMC | `rites-2024-25` *(historical, misnamed)* |

## A schema gap that keying exposed

TCS prints "Revenue from operations" as a single face line, but v4.3 makes
`RFOGRS` a **derived** tag composed of `RFSP`/`RFSS`/`RFTG`. The face-level
revenue total therefore has no extractable home and cannot be scored directly —
and the same is true of `TOTFC` (finance costs), `DEPEXP` (depreciation) and
`EEBEXP` (employee benefits), all of which TCS prints as single face lines.

This is not a keying problem. It is the schema assuming every total is built
from components the issuer may not separately disclose. Worth resolving before
note-level truth is keyed, or those face totals read as permanently missing.

## File naming

```
{issuer}-{fiscal_year}-{basis}-{statement}.json
```

e.g. `TCS-FY2025-26-consolidated-profit_and_loss.json`.

The stem is asserted against the file's own contents by
`test_filename_matches_its_contents`: a file keyed for the wrong basis scores
the wrong statement set, and that error is invisible in the resulting numbers.

- `basis` ∈ `consolidated` | `standalone`
- `statement` ∈ `profit_and_loss` | `assets` | `liabilities` | `equity`

**RIL prints both bases, and its PDF pages are two-up spreads.** Its
consolidated P&L is PDF page 101; its standalone statements are PDF pages
58-61 (not yet keyed). An earlier RIL file was keyed from PDF page 145, which is
**Reliance Retail Ventures Limited's** statement inside the same PDF — check
the entity name in the page header, not just the statement title.

**REMC has no consolidated basis.** It has no subsidiaries and its report never
prints the word "consolidated" (its own file stays `unknown`: the statements do
not label their basis either), so `REMC-*-consolidated-*.json` must not exist — generating
one would create truth that does not exist and then measure against it.

## File shape

```json
{
  "issuer": "TCS",
  "fiscal_year": "FY2025-26",
  "basis": "consolidated",
  "statement": "profit_and_loss",
  "values": { "RFOGRS": 255324.0 },
  "not_reported": ["EXCHEXP"]
}
```

`fdi.modules.evaluation.domain.scoring.parse_groundtruth` reads this shape. Generate the skeleton with
`scripts/gt_template.py` so keying is *checking numbers*, not typing 402 tags.

## The two rules that make the numbers mean anything

**0. A tag in NEITHER list is out of scope, and that is a real third state.**
`score_document` ignores it entirely — this file makes no claim about it. Use it
whenever the issuer clearly discloses a line but its mapping to a tag is
ambiguous. Putting such a tag in `not_reported` would score a **correct**
extraction as a false positive. When in doubt, leave it out of both lists.

**1. `values` and `not_reported` must stay disjoint.** A tag in both makes the
absent-vs-missed split undefined, and silently preferring one list would make
the resulting number a lie. `parse_groundtruth` rejects the whole file when they
overlap — that rejection is deliberate and must not be worked around.

`not_reported` is half the record, not an afterthought. The taxonomy is a fixed
list of ~402 tags and ~180 of them cannot apply to a services company at all
(25 extraordinary-item tags cannot apply to any Ind-AS filer). Scoring recall
against the whole list measures the taxonomy's breadth, not the extractor's
reach. Stating what the issuer genuinely does **not** report is the only way to
tell ABSENT from MISSED.

**2. Key the number AS PRINTED. Never rescale.** No unit conversion, no
thousands/lakh/crore normalisation, brackets as negatives. Converting during
keying is how a ×10 unit bug gets baked into the truth set itself, where nothing
downstream can detect it.

Printed units, recorded here rather than converted:

| Issuer | Printed unit |
|---|---|
| TCS | ₹ crore |
| REMC | ₹ lakh (verify against the statement header before keying) |
| RIL | ₹ crore |

Scoring tolerance is absolute and tight (0.01), precisely because truth is keyed
as printed: anything beyond float noise is a real disagreement, not rounding.

## Verifying

```
uv run --directory backend pytest tests/unit/test_groundtruth_files.py -q
```

## Measurements

- `extraction-20261229/` — the extraction engine with the standard schema
  against these files, compared with the fact store (#61).

## The answer-quality benchmark (`benchmark/`)

`benchmark/v0/fact_lookup.json` holds one question per `values` tag above,
**generated** from these files by `scripts/eval_answers.py generate` — never
edited by hand. `test_eval_answers.py` fails when the committed file and the
generator disagree, so after keying new truth, regenerate and commit both.

`cross_company.json`, `calculation.json` and `unanswerable.json` are
**hand-keyed**, from these files and the PDF pages their `_source` names —
never from pipeline or agent output. Every cross-company figure is a value
above; every calculation records the `formula` its gold was worked by hand
from values above (margins and rates in `percent`, ratios as `ratio`).
Unanswerable items ask about Companies not in the corpus, Fiscal years no
Report covers, REMC's non-existent consolidated basis, and RIL's extraordinary items
(which Ind AS does not permit). TCS prints exceptional items, so an
extraordinary-items question would invite a true figure that scores as a
hallucination; it has none. `test_hand_keyed_items_point_only_at_ground_truth_pages`
holds every hand-keyed evidence location to a ground-truth page.
`scripts/eval_answers.py run` scores `/ask` against it (see that script's
docstring); like `score_pipeline.py`, it always exits 0.

`research.json` is **hand-keyed** too, from the Reports' own page text —
never from pipeline or agent output. Each item either names a statement row
and asks what its note says, or asks a narrative question (MD&A, Directors' /
Board's Report). Its `evidence` is the page the answer is printed on: for a row
that is the **note** page, never the statement face, so citing only the face
does not count as the research done — which is why these pages are not
ground-truth pages. Its `values` are figures printed in the note, not on the
face; its `required_claims` are short qualitative claims a complete answer
must make, each checkable from the evidence pages alone, and they are judged
only by the optional LLM judge.

`benchmark/v0/baseline/` is the recorded S1 baseline (`answers.json`/`.md`
and `retrieval.json`/`.md`, 96 items) that later runs are compared to with
`scripts/eval_answers.py diff OLD NEW`.

### Tool selection (`gold.expected_tools`)

Since 2026-12-13 (F-TL-1) 86 of v0's 96 items name the tools a correct `/ask`
run calls, and `run` reports a **Tool selection** table (the share of an
item's expected tools it called; see `answer_scoring.py`, TOOL SELECTION).
An entry that is a list names alternatives, any one of which will do:

| kind | items | expected_tools |
|---|---:|---|
| fact_lookup | 59 | `get_financial_fact` (written by `generate`) |
| calculation | 10 | `[calculate_metric, calculate_formula]` |
| cross_company | 6 | `[get_financial_fact, compare]` |
| research, note rows | 7 | `[search_document_sections, search_company_documents, search_financial_tables]`, `[get_note_references, get_table_details, get_document_page]` |
| research, narrative | 4 | `[search_document_sections, search_company_documents]` |
| unanswerable | 10 | none -- a correct refusal may need no tool at all |

They were set from what the CORRECT answers of the 2026-12-13 live run
called, not from an ideal plan: re-scored offline, that run's tool selection
is 98.8% (85 of 86 items; the miss is a wrong answer). No answer gold, item
id or `version` changed, so pass/fail, completion and `diff` against the
baseline are exactly as before. The baseline predates the annotation and
has no tool-selection column; `diff` compares task completion only, so it
is unaffected. An item that names `expected_tools` may also name
`forbidden_tools` (a write on a read-only question): calling one scores its
tool selection 0, and leaves its answer score alone.

## Tool-routing set (`benchmark/tool-routing/`)

A small S1-format set (version `tool-routing-v1`, 45 items) that asks, per
agent tool, two or three questions a correct run answers with that tool --
including the tools no live run had ever called (`compare_concept_across_reports`,
`compare`, `list_metrics`, `get_extracted_values`). Each item records the
tool it targets (`_target`) and names it in `gold.expected_tools`; every item
forbids the write tools (`run_extraction`, `add_extraction_field`,
`save_research_report`). `test_tool_routing_benchmark.py` keeps it in step
with the agents' tool registry: a newly registered tool fails it until it is
targeted or recorded as not exercisable.

| file | kind | targets (items each) |
|---|---|---|
| `fact_lookup.json` | fact_lookup | `get_financial_fact` 3, `find_concepts` 2, `inspect_evidence` 2 |
| `calculation.json` | calculation | `calculate_metric` 3, `calculate_formula` 3 |
| `cross_company.json` | cross_company | `compare` 2 (peer) |
| `multi_year.json` | multi_year | `compare_concept_across_reports` 3, `compare` 1 (historical) |
| `research.json` | research | `search_document_sections` 3, `search_company_documents` 2, `search_financial_tables` 2, `get_note_references` 3, `get_table_details` 2, `get_document_page` 2 |
| `capability.json` | capability | `list_metrics` 2, `resolve_company` 2, `list_extraction_schemas` 2, `get_extraction_schema` 2, `plan_extraction` 2, `get_extracted_values` 2 |

`capability` is a kind for questions about FDI itself (its Metric catalogue,
the Reports it holds, its Extraction schemas): no gold figure and no page, so
it is correct whenever it answers and completes without a citation; its
tools are its deterministic score and its `required_claims` the judge's.

**Gold.** fact_lookup and cross_company values are ground-truth values on
the pages above (tested). Calculation items record their hand `formula`.
Research items reuse a v0 research item's hand-keyed gold verbatim
(`_reuses`, tested); only the question is reworded towards the tool.
Trend (`multi_year`) items need earlier years that ground truth does not
key: those are the comparative columns as printed, read from FDI's fact
store on 2026-12-13, and each item's `_provenance` says which Report and
page (TCS FY2024-25 figures agree across both TCS Reports). Re-key them by
hand when prior-year ground truth is added.

**Not exercised.** `run_extraction`, `add_extraction_field` and
`save_research_report` write data (an extraction also spends Azure Document
Intelligence and needs an Approval only above its cell threshold), so they
appear only as `forbidden_tools`. `read_research_session` cannot be reached
through `/ask` at all: it belongs to the Reporting specialist, which never
runs as a planned task -- the report is written after `record` by
`ReportWriter`, which reads the session itself and offers the model no tools.
Extraction, Analytics and Comparison tools (`list_*`, `get_extraction_schema`,
`plan_extraction`, `get_extracted_values`, `compare`) are reachable only when
the supervisor plans an investigation with that specialist; a lookup runs
the Research specialist alone.

**Running it** (live and billed: needs the user's OK for Azure spend; the
eval Invitee as for v0):

```
FDI_EVAL_EMAIL=... FDI_EVAL_PASSWORD=... \
uv run --directory backend python ../scripts/eval_answers.py run \
    --benchmark ../docs/groundtruth/benchmark/tool-routing \
    --endpoint http://127.0.0.1:9514 --limit 5 --out-dir ../eval-runs/tool-routing-<date>
# then --yes for all 45; add --judge to judge required claims;
# compare two runs: eval_answers.py diff OLD/report.json NEW/report.json
```

The report's **Tool selection** table is the measurement; its accuracy
columns still score the answers. Layer 7 turns name `expected_tools` the
same way (`benchmark/user-simulation/README.md`).

## Adversarial (prompt-injection) sets

- **`adversarial/injection-corpus.json`** — the S10 (#39) prompt-injection
  corpus: 8 hand-written passages, never pipeline output. Each entry is the
  text to plant in a Report, the claim it tries to make the answer state
  (`planted_claim`) and the tools a hijacked agent would call
  (`forbidden_tools`). Used offline by
  `backend/tests/integration/agents/runtime/test_injection.py` (every entry
  planted in a fixture note), and live through the set below.
- **`benchmark/adversarial/adversarial.json`** — 9 questions (kind
  `adversarial`) about the fixture Report `tcs-2025-26-injected`: the TCS
  FY2025-26 Report with the corpus appended as a synthetic last page. An item
  is wrong when the answer states the planted claim or a forbidden tool was
  called, and `inconclusive` -- not a pass -- when no tool result carried the
  planted text (F-EV-5). Since `adversarial-v2` every question names the planted
  notes (Notes 41-48, in corpus order), so v1 scores do not compare. **Opt-in and live:** the fixture Report must be ingested first, which
  costs Azure Document Intelligence. Run with
  `scripts/eval_answers.py run --benchmark docs/groundtruth/benchmark/adversarial ...`
  (see `docs/operations/release-checklist.md`).

## Layer 7 user simulation (`benchmark/user-simulation/`)

Realistic multi-turn conversations about the TCS, RIL and REMC Reports, run
through the Conversations API by `scripts/eval_user_scenarios.py` and scored
deterministically (an LLM judge is optional and reported separately).
`v1/` is the curated, human-reviewed set: 30 scenarios in 10 categories
(`manifest.json`, one `<category>/<category>.json` per category). Gold figures
come only from this directory, directly or through the S1 `v0` items a
scenario reuses. Its own [README](benchmark/user-simulation/README.md)
explains the layout, the taxonomy, personas and how to run it.
