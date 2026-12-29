---
status: accepted
---

# A cut-off figure is put back when it is read

The model answers in JSON, and a JSON number cannot hold a comma. That is the likely reason why it sometimes returns `99` for a printed `99,883`: in the live runs of 2026-12-29, 8 of 171 values were cut at the first separator, although the prompt forbids it. #190 flags such a value when it is shown (ADR-0004). FDI now also puts the figure back itself, on new reads, where only one printed figure can be meant.

## Decisions

- **The rule** (`whole_value` in `fdi.modules.extraction.domain.value_checks`). A number is replaced only when all of these hold. Anything else stays as read, flagged by #190.
  - It is exactly what remains of a printed figure cut at a thousands separator: `99` for `99,883`; `1` or `123` for `1,23,456`. Not `4.288` for `4,288`, which could be a change of unit.
  - One distinct printed figure fits. `1` quoted from `1,238 | 1,015` is left alone.
  - The text does not support the number in another way: as a digit or a word (`4`, `Note 4`, `10(b)`, `four`), in another unit, rounded, or as a total.
  - The figure stands in the number's own column: the first figure after a note reference for the current year, the second of exactly two for the prior year. A nil or an empty cell before it leaves this open. The parts of a {current, prior} pair are judged apart.
  - The signs agree. The prompt asks for a minus where brackets are printed, so `4` quoted from `(4,288)` has a second error, and which sign is right cannot be told.
  - The Field is numeric and not one where a small number is natural by its name or unit: per share, ratio, rate, margin, %, number of, count, days, times.
  - The quotation is the model's own. When it quotes nothing, FDI fills the snippet from the context, and that proves nothing.
- **It is applied once, where a reply becomes records** (`assemble_unit_results`), so before anything is stored. Every read passes there: first calls and follow-up rounds, forced re-reads, retries, draft runs, the agents' `run_extraction`, `POST /extract/document` and the factsheet. A reused read is not touched.
- **Stored reads and cache keys do not change.** `RETRIEVAL_CONFIG_VERSION` is deliberately not raised: that would make every read stale and pay for all of them again. An old cut-off value stays flagged until an Invitee corrects it or forces a re-read.
- **The model's number stays with the read**, as `model_value` in its provenance. Its presence is the record that FDI replaced it. The API already returns provenance, so neither a migration nor a new field is needed. `value` and `value_as_read` are the whole figure.
- **Such a value is shown as extracted, with a note**, not as needing review. After the replacement its quotation prints it, as for any other extracted value, and the low confidence, validation and tax checks still apply. A flag on values that are right would teach Invitees to ignore the flag. The note under the value names the model's number, so the change is never silent.

## Considered options

- **Ask for figures as text** (`"99,883"`). It removes the likely cause, but a new prompt makes every stored read stale. It also needs an eval and the admin's approval (ADR-0025). It remains the better fix if the prompt changes for another reason.
- **Apply it when a value is shown**, like the #190 checks. Old reads would gain too, but Financial facts, exports, corrections and comparisons read the stored value and would each have to repeat it. An Invitee's view of an old read would also change without a new read.
- **Take the first printed figure whenever the value is contradicted.** It would also "fix" RIL `TOTCIR` with a figure from the wrong line.

## Consequences

- On the saved runs, 6 of the 8 cut-off values are put back and no correct value changes. `MINT` and `DEP` stay flagged, because two printed figures fit each.
- The rule restores what the model read. It cannot tell whether it read the right line.
- A blank note cell cannot be told from a blank current-year cell when another figure follows. The rule then takes the first figure for the current year's.
- The CSV and XLSX exports and the run comparison show the whole figure without the note, as they show no other remark on a value.
