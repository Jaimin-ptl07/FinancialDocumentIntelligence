# The extraction engine on the ground-truth Reports (#61)

First live measurement of the schema-driven extraction engine (S3) with the
FDI standard schema v4.3, scored against the same 59 hand-keyed values as the
Financial fact store. `measurement.json` holds every call, score and keyed
value behind the tables below.

**Result: 26 of 59 keyed values correct (44.1% recall), none wrong (100%
precision). The fact store has 57 of 59 correct.** Of the 33 misses, 29 are
Fields the model was asked for and left out of its reply. In three of the four
Profit and Loss calls the model ended its reply after 5 to 36 of 194 Fields.

## Conditions

- **Date and code**: 2026-12-29, images built from `eed5c27`, database at
  migration 0040. One call per group, no re-runs.
- **Model**: `gpt-4.1-2025-04-14`, priced at USD 2.5 / 10 per million tokens
  and INR 95 per USD.
- **Not the deployed settings**: the worker ran with a **600 s model timeout,
  2 attempts and a 3600 s job lease** (defaults: 60 s, 4, 120 s). No call was
  retried or took longer than 60 s, so none needed them.
- **Fresh reads**: no stored read was reused. Each job ran once.
- **Consolidated results come from a draft.** Every group of the standard
  schema prefers `standalone`, and a run reads a Report on one basis. The two
  consolidated targets therefore ran an unpublished fork that differs only in
  `basis_preference`. The published schema cannot produce those figures for a
  Report that prints both bases.
- **Groups**: only those with ground truth. Cash Flow was not run.

## Scores

Correct / keyed. "Wrong" is zero for the engine throughout.

| Target | Schema | Statement | Engine | Fact store |
|---|---|---|---:|---:|
| REMC (`rites-2024-25`) | standard v1 | Profit and Loss | 1 / 9 | 8 / 9, 1 wrong |
| TCS standalone | standard v1 | Profit and Loss | 0 / 11 | 11 / 11 |
| RIL consolidated | draft fork | Profit and Loss | 2 / 12 | 11 / 12, 1 wrong |
| TCS consolidated | draft fork | Profit and Loss | 10 / 11 | 11 / 11 |
| TCS consolidated | draft fork | Assets | 7 / 7 | 7 / 7 |
| TCS consolidated | draft fork | Liabilities | 6 / 6 | 6 / 6 |
| TCS consolidated | draft fork | Equity | 0 / 3 | 3 / 3 |
| **Total** | | | **26 / 59** | **57 / 59** |

The fact store is the export of the same day, scored by the same script. REMC
prints no basis (its truth is keyed `unknown`); both sides are scored on what
FDI stores for it, `standalone`.

**Wrong values.** Engine: none. Fact store: RIL `SOP` -14979 (printed 144) and
REMC `DT` -450.34 (printed 450.34).

**Why the engine missed 33:**

- **29 unanswered**: 8 REMC, 11 TCS standalone, 10 RIL.
- **1 answered null**: `PB3NTAX`, TCS consolidated (printed 70,013).
- **3 never computed**: `TOTEQ`, `TOTOTEQ` and `TOTEQNR` are derived. The
  first two need every one of their inputs and most were null; the last has no
  usable formula. The model was never asked for these totals.

## Calls

| Target | Group | Asked | With a value | Null | Unanswered | Answered positions | Prefix? | Finish | Tokens in / out | Seconds | INR |
|---|---|---:|---:|---:|---:|---|---|---|---:|---:|---:|
| REMC | P&L | 194 | 6 | 30 | **158** | 1-36 | yes | `stop` | 35,412 / 2,172 | 15.5 | 10.47 |
| TCS standalone | P&L | 194 | 0 | 10 | **184** | 1-10 | yes | `stop` | 32,133 / 1,801 | 10.8 | 9.34 |
| RIL consolidated | P&L | 194 | 2 | 3 | **189** | 174-178 | **no** | `stop` | 38,685 / 381 | 6.0 | 9.55 |
| TCS consolidated | P&L | 194 | 26 | 168 | 0 | 1-194 | complete | `stop` | 31,267 / 10,354 | 40.7 | 17.26 |
| TCS consolidated | Assets | 108 | 18 | 90 | 0 | 1-108 | complete | `stop` | 20,186 / 10,535 | 37.1 | 14.80 |
| TCS consolidated | Liabilities | 77 | 11 | 66 | 0 | 1-77 | complete | `stop` | 18,603 / 5,539 | 20.4 | 9.68 |
| TCS consolidated | Equity | 43 | 17 | 26 | 0 | 1-43 | complete | `stop` | 16,714 / 3,144 | 13.2 | 6.96 |

Total INR 78.06 from the usage ledger. Positions are in schema order.

- **The model ends the reply itself.** Every call finished with `stop`: no
  token limit, timeout or invalid JSON was involved.
- **It is not simply "the end gets cut off".** RIL's reply held only the five
  tax Fields near the end of the list.
- **It is not deterministic in group size.** The same 194-Field group was
  answered in full once.
- **What was answered was right.** All 26 keyed values that came back match.

## Recommendation on splitting groups

1. **Split Profit and Loss.** It holds 194 Fields, not the roughly 100 the
   issue assumed, and it lost most of its Fields in three calls out of four.
2. **Do not split the others on this evidence.** Assets (108), Liabilities
   (77) and Equity (43) were complete, but each only once and all on the
   Report whose P&L was complete too. Group size and Report cannot be told
   apart here, so 108 is not shown to be a safe size.
3. **Ask again for unanswered Fields, whatever the size.** The engine already
   records them as `failed`; only a manual retry reads them again.
4. **Measure the split before adopting a size.** Each extra call re-sends the
   retrieved context, so more calls cost more input tokens.

## After splitting and asking again (#184)

Measured the same day on the same four targets, every value read again.
`measurement-184.json` holds the calls, scores and errors.

**No Field was left unanswered. 52 of 59 keyed values are correct (was 26),
2 are wrong (was 0) and 5 are missing.** Total INR 139.9 (was 78.06).

A call asks for at most 110 Fields, so Profit and Loss takes two (91 + 103),
and Fields a reply leaves out are asked for again, at most twice.

| Target | Calls | Rounds | Unanswered before / after | Correct before / after | INR before / after |
|---|---:|---:|---:|---:|---:|
| REMC | 2 | 1 | 158 / 0 | 1 / 7 of 9 | 10.47 / 24.21 |
| TCS standalone | 3 | 2 | 184 / 0 | 0 / 11 of 11 | 9.34 / 34.68 |
| RIL consolidated | 2 | 1 | 189 / 0 | 2 / 11 of 12 | 9.55 / 26.07 |
| TCS consolidated, 4 groups | 5 | 1 | 0 / 0 | 23 / 23 of 27 | 48.70 / 54.93 |

- **Splitting alone is not enough.** TCS standalone still left out 32 Fields
  in its first round; the follow-up answered all of them.
- **Two wrong values**, both read by the model, not caused by the split. RIL
  `PBMI` was stored as 84707 while its own snippet quotes 84,207. REMC `CT`
  came from the tax note on page 82 (2231.41), not the statement (2681.75).
- **The 5 missing** were answered null (REMC `PBMI`, TCS consolidated
  `PB3NTAX`) or are the three derived equity totals described above.
- One run per target: no estimate of variance.

## Checking a value against its own evidence (#190)

The keyed scores understate the errors. Comparing all 171 stored values of the
#184 runs with the text the model quoted for each found **10 misread values**;
only one of them, RIL `PBMI`, is keyed.

| Value against its quoted text | Values | Verdict |
|---|---:|---|
| Printed there (other digit grouping, or brackets for a minus) | 151 | supported |
| Printed as nil (`-`, `NIL`), stored as 0 | 3 | correct |
| The total of several quoted lines | 6 | correct |
| Printed with a space inside the figure (`9 453`) | 1 | correct |
| Cut off at the first separator (`4,288` stored as 4) | 8 | **misread** |
| Wrong digit (RIL `PBMI`: `84,207` stored as 84707) | 1 | **misread** |
| Another line quoted (RIL `TOTCIR` 69338, quoting net profit 80,775) | 1 | **misread** |

No value differed by sign, unit or rounding, came from a truncated quotation or
from the column of another year. The 8 cut-off values are TCS standalone `DEP`
and TCS consolidated `FCTR`, `MINT`, `OPBAL`, `PNLB`, `OCI`, `APPDIV` and
`TOTREREP`.

Such a value is now kept as read and shown as **needs review**, with the figures
its quotation prints. REMC `CT` is flagged by a second check: profit before tax
less 2,231.41 is already the profit after tax, though the Report also has a
deferred tax of 450.34, so 2,231.41 is the net of the two.

| Saved runs, judged again (no model call) | Values | Flagged | Correct values flagged |
|---|---:|---:|---:|
| #184 runs | 171 | 11 | 0 |
| First runs of the day, not used to design the checks | 80 | 1 | 0 |

The one flag in the first runs is TCS consolidated `OCIURGI` -835, which its
quotation (`(870)`, `220`) does not add up to; the statement gives -1,031.

- **Scores are unchanged**: 52 of 59 correct, 2 wrong, 5 missing. Both wrong
  values, and no correct one, now need review.
- **These checks repair nothing.** Taking the first figure of the quotation would fix
  `PBMI` and the cut-off values, but give `TOTCIR` a wrong figure that then
  looks confirmed.
- **Not caught**: a wrong figure that its quotation does print (another line,
  year or basis), and a note preferred over the statement for any line other
  than current tax. Comparing with the Financial facts does not help there: 41
  of the 124 values that have a fact differ from it in size, and only 8 of
  those 41 are among the wrong values found here.

## Putting cut-off figures back (ADR-0030)

New reads put a cut-off figure back when exactly one printed figure fits.
Replayed over the saved results, without a model call:

| #184 runs, value flagged | Stored | Put back | By hand |
|---|---:|---:|---|
| TCS consolidated `FCTR` | 6 | 6,312 | right, also in the first run |
| TCS consolidated `PNLB` | 49 | 49,210 | right, also in the first run |
| TCS consolidated `APPDIV` | 39 | 39,437 | right, also in the first run |
| TCS consolidated `TOTREREP` | 99 | 99,883 | right, also in the first run |
| TCS consolidated `OCI` | 2 | 2,711 | right for the quoted line: 51,921 less 49,210 |
| TCS consolidated `OPBAL` | 94 | 94,394 | right for the quoted line, which prints it three times |
| TCS consolidated `MINT` | 1 | - | left flagged: `1,238` and `1,015` both fit |
| TCS standalone `DEP` | 4 | - | left flagged: `4,288` and `4,220` both fit |
| RIL `PBMI`, `TOTCIR` | 84707, 69338 | - | left flagged: not cut off |

- **6 of 8 cut-off values are put back.** The other 163 values of these runs and
  all 80 of the first runs stay as they are.
- **The rule on cuts it was not built from.** Each correct figure of both sets
  was cut at each of its separators and given to the rule: of 143 cuts, 103
  came back right, 40 were left alone and none came back wrong. The two sets
  read the same Reports, so many lines are in both. Most of the 40 have a prior
  year that starts with the same digits.
- **Scores would not change**: no cut-off value is keyed. Totals built on the
  six may change.
- **"First run" agrees** means the first runs of the day read the same figure
  whole. For `OPBAL` and `OCI` they quoted another line, so which line the
  Field means is not settled here.

## Limits

- Four targets on three Reports, one call each: no estimate of variance.
- No ground-truth file lists known-absent tags, so an invented value for an
  absent line would not show. Precision covers the keyed tags only.
- Most Fields are not keyed. The values returned for them were not checked.

## Reproduce

`scripts/measure_extraction.py plan`, then `run TARGET --yes --out-dir DIR`
(billed). Score each record with `scripts/score_pipeline.py --extraction
DIR/TARGET.record.json --issuer ISSUER --detail`, adding `--unlabelled-as
standalone` for REMC. `run` also saves `TARGET.calls.json`: calls, rounds and
what each round answered. To read again, use `--force` for the published
targets and a new `--label` for the consolidated ones.
