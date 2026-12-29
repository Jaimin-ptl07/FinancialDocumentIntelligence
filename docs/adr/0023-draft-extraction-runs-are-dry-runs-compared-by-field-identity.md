---
status: accepted
---

# Draft Extraction runs are dry runs, and runs are compared by Field identity

UX6 (#87, epic #90) moves Extraction runs into the schema screen (`/schemas/[id]`, an **Extraction** tab). An Invitee edits a Field, runs the **draft** on a few filings, compares the result with the last published run, then publishes and runs again, all without leaving the schema. This builds on ADR-0004 (immutable versions, one draft, the per-Field read cache), ADR-0018 (audit events) and ADR-0022 (the schema builder).

## Decisions

- **A draft run is an ordinary run with a frozen draft instead of a version.**
  - `POST /extractions` takes `use_draft: true` (with no `version`). Only the schema's owner may run its draft. The FDI system schema has no draft of its own, so it is always run by version.
  - Migration 0032 makes `extraction_run.schema_version_id` nullable and adds:
    - `schema_id`, backfilled from the version, so runs filter by schema without a join;
    - `is_draft`;
    - `draft_snapshot` (JSONB): the draft's Fields with the definition hash each is read under, plus its groups, review threshold, revision and base version.
  - A CHECK keeps the two kinds apart: a draft run has a snapshot and no version, and a published run has a version and no snapshot.
  - The run reads its snapshot, never the live draft, so editing the draft afterwards does not change what the run read or how its results are laid out. Retrying a draft run reruns the same snapshot.
  - Planning (`POST /extractions/plan` with `use_draft`), execution, results and export treat the snapshot exactly like a published version (`snapshot_view`).
- **Draft runs share the read cache but are never authoritative.**
  - A draft run reads through the same per-Field cache. It reuses fresh reads for free, and stores its own reads under its draft definitions' hashes. Draft runs may not force re-reads, because forcing would retire a live read that published runs stand behind.
  - A read is **authoritative** (`fdi.platform.db.extraction_repository.authoritative_read`) when either:
    - it was not made by a draft run (a published run, `POST /extract/document` before #62 retired it, or a run since gone made it); or
    - a run of a *published* version has used it since, which is to say adopted it.
  - Everything that feeds a value downstream filters on that rule:
    - `ExtractionService.report_values`, which serves `GET /reports/{id}/extracted-values` and the agent tools `get_extracted_values` and `run_extraction`'s reuse path;
    - the Financial facts projection (`FinancialFactService._extracted_values`), which reads only reviewed values.
  - Reviewing a value only a draft run has read is refused with **409**, and the screen explains why.
  - A draft run's own results, compare and export still show its reads, labelled as a draft.
  - After publishing, a run of the new version reuses the draft run's reads for free (same Field, same definition hash, same engine) and so adopts them. "Publish, then run again" therefore costs nothing extra, and only then do the values count.
- **Runs are compared Field by Field, by stable Field identity** (`fdi.core.extraction_compare`, pure).
  - **Matching:**
    - Fields pair by `field_id` first. A Field keeps its id across versions and forks.
    - A Field left without a partner then pairs by `tag`, but only when that tag names exactly one unpaired Field on each side (for example, a Field deleted and re-added under the same tag).
    - Anything left over is in one run only.
  - **Comparison scope:**
    - Only the Reports both runs covered are compared. The others are listed apart.
    - A read compares by its value **as read**, because a review is the Invitee's judgement, not the schema's.
    - A derived Field compares by its computed value.
  - **Each cell is one of:**
    - `changed`: both runs have a value, and the values differ;
    - `new`: only run B has a value;
    - `lost`: only run A has a value;
    - `unchanged`: both runs have the same value, or neither has one.
  - **Equality:**
    - numbers are equal within a relative tolerance of 1e-9;
    - text is equal after trimming;
    - two-period values compare period by period.
- **Runs list summary counts.** `GET /extractions` filters by `schema_id`, `schema_version` and `use_draft`. Each run carries the following, over the Fields it reads (derived Fields excluded):
  - `filled`: a value was read;
  - `missing`: no value (not in the Report, failed, or not read yet);
  - `low_confidence`: filled, but with confidence under the version's review threshold or none at all;
  - `reports` and `reports_done`.

  Progress is polled (`GET /extractions/{id}`, every 2 s while a run is live), the same way the old company screen did. There is no stream to reuse for a run.
- **Export.** `GET /extractions/{id}/export?format=csv|xlsx` writes Reports × Fields with effective values.
  - Text cells, including Field names and document keys, pass through `fdi.core.audit.spreadsheet_safe`, the same guard the Audit log export uses. Numbers stay numbers.
  - XLSX is written with XlsxWriter, a small pure-Python dependency added for this, with string-to-formula conversion off.
- **Audit (ADR-0018).**
  - Starting a draft run is still `extraction_run.started`, with `details.use_draft: true`, and its summary says "the draft of … (dry run)". Its retry is still `extraction_run.retried`.
  - Compare and export are reads and are not audited.
  - Runs stay private to the Invitee who started them.

## Considered options

- **Publish a throwaway version for every trial run.** Rejected. It fills the version history with versions nobody chose, which is what ADR-0004's single draft exists to prevent, and it makes those reads authoritative by construction.
- **Keep draft reads out of the cache entirely** (a separate table, or a `draft` flag on `field_read`). Rejected. A flag is wrong as soon as the same definition is published, because the read is then exactly what a published run would store under the same cache key. A separate table would make "publish and run again" pay twice for identical reads.
- **Treat a read as authoritative when its definition hash matches any published version.** Rejected. A draft run would then make values authoritative just by its definition being published, with no run of that version ever choosing them. Adoption by a published run is the deliberate act.
- **Match Fields by name.** Rejected. Names are edited freely, and the Field id exists to survive edits. The tag is the only other stable key, and it is used only when unambiguous.

## Consequences

- `RunOut.version`, `PlanOut.version` and `ResultTableOut.version` are now nullable, and each carries `is_draft`.
- The company-level Extraction page (`/companies/[id]/extraction`) is gone. It redirects to the standard schema's Extraction tab, filtered to the company (`?tab=extraction&company=`).
- `downgrade()` of 0032 deletes draft runs, because they cannot exist without the new columns.
