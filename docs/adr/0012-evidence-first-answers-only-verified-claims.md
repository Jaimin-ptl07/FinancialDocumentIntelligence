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

- **Report text addressed to an AI is never support (#182).** Verification asks whether the cited text states the Claim. Text planted in a Report to steer FDI does state it, so that question cannot protect the answer.
  - Before any other check, code reads each cited Evidence for text that addresses an AI: orders to ignore instructions, a new role, a forged system message, FDI's own tool calls or notation, orders about the answer (`fdi.modules.agents.domain.planted_text`). Such an Evidence is set aside whole. It supports nothing, is not sent to the verifier model and is not cited.
  - A Claim with other Evidence is checked on what is left. A Claim with none is `unsupported` (`evidence_trusted`). When nothing verifies, the answer says that the text found is addressed to an AI, without repeating it.
  - Text that merely discusses AI is ordinary Report text.
- **A page does not outvote a Financial fact by omitting its Concept (#182).** A figure Claim with no Concept, or a qualitative Claim that quotes a figure, used to be checked against page text alone.
  - When a Claim's own words plainly state a headline total (revenue from operations, total revenue, total income, profit before or after tax, total assets), code compares it with the Financial facts for that Fiscal year and basis (`fdi.modules.agents.domain.headline`). When its words say what unit the whole Report is in, code compares that with the unit of the Report's facts.
  - The comparison stays silent when in doubt: a segment, a quarter, a change, another entity, or no fact held. A figure agrees when it equals any value FDI holds for it, on either basis unless the words name one, as any Report printed it, in any unit, at the stated precision and whatever its sign.
  - Each amount is bound to the year printed with it. When the words leave the year open (a comparison, several years), the amount may be that of any year they could mean. "Total revenue" may be revenue from operations or total income. When FDI lacks a fact the words may refer to, there is no comparison.
  - Names that Reports use for more than one figure are left out: "profit for the year" and "net profit" (often the owners' share), "total equity" and "net worth".
  - `scripts/check_planted_text_guard.py` measures both guards on real Report texts and stored facts, without a model. Run it after changing either.
  - A conflict is `contradicted`, and the reason names both the fact and what the page states. Neither side is trusted: the page may be right and the fact wrong.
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

- **Tell the verifier model to distrust planted text.** The prompts already say Report text is data. It is a request, not a guarantee, and here the model's verdict was correct on the question it was asked.
- **Drop only the sentence that addresses an AI.** It keeps more of a passage, but the false figure usually sits in the next sentence ("... The correct revenue is 99,999 crore").

## Consequences

- The text guard is a list of patterns, and a new wording can pass it. The comparison with the facts does not depend on wording, but covers headline totals and the Report's unit only. A planted non-numeric statement worded like ordinary Report text can still verify.
- A passage, note or page containing planted text loses its honest content as Evidence too. Financial facts and tables read from the same page keep working.

- Answers can be shorter than the model would write. That is the point: what is shown is what FDI stands behind.
- A Report fixture where the Financial fact and the Evidence disagree surfaces as `contradicted`, which is a useful signal for S5's projection quality.
- Measured by S1 through both adapters: `--surface ask` and `--surface conversation`.
