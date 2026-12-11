---
status: accepted
---

# Evidence-first answers: only verified Claims reach the answer

Every statement an answer makes is a **Claim** tied to the Evidence it rests on. Every Claim is verified before the answer is written. The answer is written from verified Claims only, and a figure that is not a verified Claim never appears in its text. Claims FDI could not verify are shown apart, labelled, with the reason. This decides the design's ADR-010 for S7 (#36).

## Decisions

- **A Claim is a pure `core` type** (`fdi.core.claims.Claim`). It records:
  - its text and kind (`figure` or `qualitative`) and its Evidence ids;
  - for a figure: Company, Concept (when known), Metric (when computed), Fiscal year, basis, the value as stated, and its scale word;
  - its status and per-check results.
- **A figure is verified by lookup, never by a model.** Pure checks (design §4.6) run over what the pipeline reads for the Claim (`fdi.pipeline.verification`):

  | check | passes when |
  |---|---|
  | evidence_exists | every cited id resolves (S4 `inspect`) |
  | company | the Evidence's Report is the Claim's Company's |
  | fiscal_year | the Evidence speaks for the Claim's year. A fact is its Report's current column; a table cell is the year its column header prints; narrative text covers the Report's year and the comparative year |
  | basis | consolidated/standalone agree (unknown is not a pass) |
  | unit | the printed scale agrees (crore is not lakh) |
  | value | equals the Financial fact, or a figure the Evidence states, within half a printed step, compared in the Claim's unit |
  | reconciliation | a computed figure equals the Metric S5 recomputes |

- **Status follows from the checks.**
  - A wrong scope (company, year, basis or unit) is `unsupported`.
  - A different value stated by the fact or Evidence, or a failed reconciliation, is `contradicted`.
  - Nothing failed but nothing confirmed the value is `inconclusive`.
  - Otherwise the Claim is `verified`.
- **A qualitative Claim's support is a model judgement, and it is recorded as one.**
  - Its Evidence must exist and belong to the Company; that part is deterministic.
  - Then one verifier call judges each Claim against only its cited Evidence text, inside a data block.
  - The check is stored as `qualitative_support`, with detail `model judgement: ...`, never passed off as a lookup.
- **The answer policy** (`fdi.core.answer_policy`, pure):
  - The writer is given verified Claims only, numbered, and must cite them as `[n]`.
  - Its text is then checked: every figure in it must be a verified Claim's value, at the precision the text prints it. Citation markers, fiscal-year labels, years, and figures in the question or the scope line are not figures FDI claims.
  - A violation discards the text and renders the verified Claims deterministically. `policy_replaced` records that it happened.
  - No verified Claim yields "FDI could not verify an answer...", never a guess. When the fact tools reported gaps, it states them instead -- each missing Concept, Fiscal year and basis with why (no Report, not processed, missed, not found) -- and the Fiscal years and bases FDI holds for the Company (#140). That states absence, never a value, and passes the same figure check.
- **Insufficient evidence gets one more look, not a loop.**
  - When key figure Claims fail verification, or research found nothing, the supervisor adds one research task that names the failures and their reasons, within the dispatch budget. New Claims are verified the same way.
  - Budget exhaustion answers from whatever is verified, with the run `completed_partial` and the reason.
- **Citations are the verified Claims' Evidence.** Each Evidence appears once, with the Claim numbers it supports, the Report (doc id, key, version), page, section, basis, table/cell and bounding regions.
  - One shape for every answer; `/ask` maps it onto its historical citation view.
  - Unverified Claims' Evidence is not cited as support.

## Considered Options

- **Verify, then write from verified Claims only, then check the text** (chosen).
- **Ask the writer to only state supported things.** That is a prompt, not a guarantee; the hallucinated-figure test shows a writer restating a contradicted figure, which the policy removes.
- **Verify everything with a model ("LLM as judge").** It is uniform, but a figure check is a lookup, and a model's opinion on "2,67,021 = 2,67,021" is both costlier and less reliable.
- **Show unverified Claims inline, flagged.** It is more fluent, but a flag is easy to miss, and the design's rule is that an unverified figure is never presented as an answer.

## Consequences

- Answers can be shorter than the model would write. That is the point: what is shown is what FDI stands behind.
- A Report fixture where the Financial fact and the Evidence disagree surfaces as `contradicted`, which is a useful signal for S5's projection quality.
- Measured by S1 through both adapters: `--surface ask` and `--surface conversation`.
