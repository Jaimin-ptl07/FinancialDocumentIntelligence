---
status: accepted
---

# One schema builder: system schemas, forks with lineage, and change notes

UX5 (#86, epic #90) merges the legacy **Extraction schema** screen (`/schema`, one JSON document edited through `GET`/`PUT /schema`) into the **schema builder** (`/schemas`). Every schema, the FDI standard one included, is now listed, read, versioned and published the same way, through `/api/v1/extraction-schemas`. This builds on ADR-0004 (immutable versions, single draft) and records the audit actions ADR-0018 requires.

## Decisions

- **The standard schema is a system schema, not a special screen.**
  - It already lives in the Postgres schema store as an FDI-owned schema (`owner_user_id IS NULL`, `standard_key = 'fdi-standard'`), with its versions imported from the v4.3 document (ADR-0004). #86 adds no new storage for it. It only shows it in the builder.
  - The API labels it `owner_kind: "fdi"`. Any write to it (draft edits, publish, restore, discard) is a **403** that says it is a read-only system schema and should be forked. Reading, validating, diffing and forking it are open to every Invitee.
- **Forking is its own route, and a fork records its lineage.**
  - `POST /extraction-schemas/{id}/fork` copies a published version (the latest by default, or `version`) into a new schema owned by the caller.
  - Migration 0031 adds `extraction_schema.forked_from_schema_id` (`ON DELETE SET NULL`) and `forked_from_version`. The older `POST /extraction-schemas` with `copy_from` records the same lineage, so both kinds of copy read the same.
  - Field identities are kept, so a fork reuses every read its source paid for.
  - Both routes record `schema.forked`.
  - A fork starts as a draft only. Its v1 is the caller's first publish.
- **Publishing requires a change note.**
  - `PublishIn.notes` is required. A note that is blank after trimming is refused with 422 by `SchemaService.publish`, which is also what the agent tools call.
  - The note is stored on the version (`extraction_schema_version.notes`, which already existed) and returned in the version list with the publisher's email.
  - Versions published before this change may have an empty note and stay valid. No backfill is done.
- **Restoring and discarding are draft writes.**
  - `POST /versions/{v}/restore` copies version *v* into the draft (`schema.draft_restored`).
  - `POST /draft/discard` makes the draft equal to the latest version, or empty before the first publish (`schema.draft_discarded`).
  - Both use the same revision compare-and-set as every other edit, so a stale tab still gets a 409 and revisions only ever grow.
  - The versions themselves never change.
- **Validation is a dry run that reports per Field.**
  - `POST /draft/validate` judges the stored draft, or the Fields and groups a client is about to save, and writes nothing. It is on the audit allowlist as a dry run.
  - Its errors are exactly what saving or publishing would refuse (`validate_fields`, plus parse errors per submitted Field).
  - Its warnings bring across the legacy `/schema/validate` rules where they still apply (`fdi.core.extraction_schema.review_fields`):
    - a schema with no Fields;
    - no tagged Field;
    - a group with no Fields;
    - a derived Field with no inputs.
  - It also adds new warnings that Fields-as-data allow:
    - a `diff` with one input;
    - numeric rules on a non-numeric Field;
    - duplicate untagged names in one group.
  - The legacy rules about document shape are not carried over. The parser enforces their equivalents before a Field exists.
- **The list carries what the UI needs.**
  - Each schema shows its owner kind and email, its latest version, and the draft's status (revision, Field count, and Fields added, removed or changed since that version).
  - It also shows the lineage, and `last_run_at`, the caller's own latest Extraction run of the schema. Runs are private, so the value is per caller.

## What does not change (and why)

*(Amended by #62, below: the two extraction routes are retired; the `/schema` routes stay.)*

- **`POST /extract/document` and the factsheet still read the v3.2 YAML/JSON document** (`FDI_EXTRACTION_SCHEMA_PATH`, editable through `GET`/`PUT /schema`). Moving them to the standard schema in Postgres is #62. That work is blocked on #61's measurement, which needs Azure.
- **So the legacy `GET /schema`, `PUT /schema` and `POST /schema/validate` stay on the backend, unchanged**, because that pipeline still reads the document they serve.
- **The frontend no longer calls them.** Their client helpers are removed, and `/schema` redirects to `/schemas` (ADR-0017). They should be retired together with #62.

## Considered options

- **Fold #62 into #86**, moving every reader to the Postgres standard schema now. Rejected: it changes what `/extract/document` returns (the Fields and the `module` keys) without the measurement #61 asks for.
- **Fork as `POST /extraction-schemas` with `copy_from` only.** Rejected as the only way: a route on the source schema reads better and defaults sensibly, and lineage now needs recording anyway. The old body stays for compatibility.
- **Discard by deleting the draft row.** Rejected: revisions would restart at 0, and a tab from before the discard could match again. Writing the latest version through compare-and-set keeps the invariant from ADR-0004.
- **Validation warnings as errors**, which is what the legacy gate did. Rejected: publishing has always allowed an empty schema or an untagged one, and turning those into errors would make existing schemas unpublishable.

## Consequences

- The `/schemas/[id]` screen is a tabbed workspace (`Editor | Versions`). #87 adds an `Extraction` tab beside them.
- Every caller of publish must send a note. That includes tests, scripts and the agent tool (which already did).
- Migration 0031 runs in parallel with #85's 0030. Whichever merges second re-points its `down_revision`.

## Amendment (#62, 2026-12-29): the schema-document extraction routes are retired

`POST /extract/document` and `POST /factsheet/document` are removed instead of being moved to the standard schema. `/api/v1/extractions` already runs the same engine over stored schemas, with versions, review and export, and the website called neither route.

- **The routes answer 404**, like any unknown path. The code only they used is deleted: the document-shaped entry point of the engine, the writer of the MinIO extraction record, and the factsheet's derivation, ratios and XBRL export.
- **History still reads.** The `extract` and `factsheet` job kinds stay in the vocabulary and in the database constraint, so old jobs list and their results open. Usage rows keep the source `extract_document`, which Extraction runs also write. No migration.
- **A job of a retired kind that is still queued, or is redelivered, ends `failed`** with a message naming `/api/v1/extractions`. It never runs or retries.
- **The schema document itself stays.** `fog_mapping`, `fog_reason` and the Financial facts projection load it (`load_schema`, `FDI_EXTRACTION_SCHEMA_PATH`), and its content is part of those stages' cache keys, so this change leaves their versions and keys alone.
- **`GET`/`PUT /schema` and `POST /schema/validate` stay for now**: `PUT /schema` is how the FOG is given a tagged schema document without a redeploy. They can go once those stages read the standard schema from Postgres.
