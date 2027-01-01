# The FDI Pipeline, End to End — Annual Report PDF → Extracted Facts

**Written:** 2026-08-03 (branch `fix/document-level-basis-scoping`) · **Updated:** 2026-12-12
(file paths, stage list, services, layering and run commands brought up to date
with `main` after the modular-monolith restructure, ADR-0027) · 2026-12-29:
`POST /extract/document` and `POST /factsheet/document` retired (#62); §9 now
describes the engine as `/api/v1/extractions` runs it
**Scope:** what actually *runs* today, step by step, from a PDF upload to a
field-extraction record. Everything below was read out of the code, not the
specs; where a spec describes something not yet wired, it is called out in
[§12](#12-what-is-live-vs-what-is-designed-but-not-wired).

> **Paths.** Code paths below are relative to `backend/src/fdi/`, and `modules/`
> means `backend/src/fdi/modules/`. The backend is a modular monolith
> (ADR-0027): the pre-restructure packages `fdi.core` (pure domain),
> `fdi.pipeline`, `fdi.platform` and the single `fdi/api/routes.py` no longer
> exist. If an older doc or commit names one of those paths,
> [modular-monolith-path-map.md](modular-monolith-path-map.md) gives its current
> home; [modular-monolith.md](modular-monolith.md) is the guide to the layout.
>
> **What this document does not cover.** It follows a PDF through ingestion and
> the extraction engine. The Financial Object Graph and the
> Financial facts projection (§7.6 lists their stages), Extraction schemas and
> review around the engine, hybrid retrieval as the research agent
> uses it, and the agents themselves are described in
> [modular-monolith.md](modular-monolith.md) §6 (the agentic research trace) and
> in the ADRs.

---

## 0. The two halves, in one picture

The system is two distinct machines joined by an object store and a Postgres
registry:

```
  PDF ──POST /api/v1/companies/{id}/reports──┐  (dispatches ocr itself)
  PDF ──POST /documents (legacy)─────────────┤  (then POST /documents/{id}/ocr)
                          ┌──────────────────▼──────────────────────────┐
                          │ INTAKE  checksum · dedup · version · store   │
                          └───────────────────┬─────────────────────────┘
                                              ▼
   ╔═══════════ ASYNC INGESTION DAG (Celery, 22 stages + test stage `ping`) ═══════════╗
   ║  ocr → normalize → ast → {graph → provenance → basis} → chunks → embedding → index ║
   ║        structure ↗            semantic ↗                                          ║
   ║  facts branch: basis → {statement_index, note_index} → fog_objects                ║
   ║                → fog_mapping → fog_reason   (then: project Financial facts)        ║
   ║  side branches: linking, ontology → quality → knowledge, graph_load, issuer        ║
   ╚═══════════════════════════════════════════╤═══════════════════════════════════════╝
                                               │ artifacts in MinIO,
                                               │ run rows + graph + facts in Postgres,
                                               │ chunks in Milvus
                                               ▼
                          ┌─────────────────────────────────────────────┐
   run ◀─POST /api/v1/extractions─┤ EXTRACTION RUN (Celery, kind `extraction`) │
   (GET /api/v1/extractions/{id})  │ schema → units → retrieval → LLM → reads   │
                          └─────────────────────────────────────────────┘
```

**Half 1 (ingestion)** is a content-addressed, cached, fan-out DAG driven by
Celery. It is *document-shaped*: it knows nothing about the field schema.

**Half 2 (extraction)** is a queued Extraction run (`POST /api/v1/extractions`
answers 202 with a `run_id`; a Celery worker runs it and the values are read from
`GET /api/v1/extractions/{run_id}/results`). It is *schema-shaped*: it reads a
version of a stored Extraction schema (ADR-0004/0023), groups its Fields into
Retrieval Units, and runs one retrieval per unit, and as few LLM calls as its size
allows (§9.9). The engine is
`modules/extraction/services/extractor/orchestrator.py::extract_fields`.

The seam between them is deliberate. Ingestion is expensive and cached
forever; extraction is cheap to re-run against a new schema.

---

## 1. Topology and layering

### 1.1 Runtime services (`docker/compose.yml`, project name `fdi`)

| Service | Image | Role |
|---|---|---|
| `postgres` | postgres:18.4 | Document registry, `stage_run` rows, usage events, structure graph (`graph_node`/`graph_edge`, ADR-0026), Financial facts, jobs, agent runs, audit log |
| `minio` | MinIO (digest-pinned GHCR mirror, ADR-0001) | Artifact store — source PDFs, every stage artifact, extraction records, the editable schema |
| `rabbitmq` | 4.3.2 | Celery broker |
| `redis` | 8.8.0 | Celery result backend, rate-limit counters |
| `milvus` (+`etcd`) | v2.6.20 | Vector + BM25 index over chunks; starts with the default stack (no profile) |
| `migrate` | backend image | one-shot: `alembic upgrade head && fdi-agent setup-checkpoints && fdi-agent seed-registry`, runs to completion first |
| `api` | backend image | FastAPI, port 8000 |
| `worker` | backend image | Celery prefork worker, queue `celery` (stages, jobs). With two lanes (§7.12) `azure-worker` takes the steps that wait for Azure |
| `agent-worker` | backend image | Celery prefork worker, queue `fdi.agent` (agent runs) |
| `outbox-relay` | backend image | `fdi-agent relay`: publishes the transactional outbox (ADR-0010) |
| `frontend` | Next.js | profile `ui` (the only profile in `compose.yml`), port 3000 |

External (not in Compose): **Azure Document Intelligence** (OCR) and **Azure
OpenAI** (used for section classification, FOG mapping, field extraction and
the agents; the live model per operation comes from the prompt/model registry,
ADR-0025). Embeddings are **local** — BGE-small via fastembed, 384-dim, CPU.

### 1.2 Package layering (enforced by import-linter)

```
fdi/main.py, lifespan.py, api/, workers/, cli/   entrypoints (composition)
fdi/modules/<module>/                            13 business modules, in a fixed order:
    identity → audit → llmops → usage → jobs → documents → companies
    → facts → retrieval → extraction → agents → research → evaluation
    (each: domain/ pure · services · repository · models · schemas · router)
fdi/infrastructure/, observability/              shared adapters (db, MinIO, broker,
                                                 Azure OCR, BGE, LLM policy, tracing)
fdi/core/                                        app plumbing: config, logging, security
fdi/shared/                                      tiny pure kernel (hashing, numbers, ...)
```

A module may import only lower modules, and from outside only through their
public `__init__.py` (and `domain`); the one exception is that a module's
repository may read another module's `models` for read-only joins.
`domain/` and `shared/` stay pure (no I/O, config, clock or RNG).
The contracts live in `backend/.importlinter` and are checked by
`lint-imports --config .importlinter` (run from `backend/`) locally and in CI.
The HTTP surface is assembled by `fdi/api/router.py::include_routers`, which
includes every module's router(s) in a fixed registration order; the
ingestion stages are registered by `fdi/workers/composition.py`. See
[modular-monolith.md](modular-monolith.md) §3 for every rule.

Two conventions run through the whole codebase and explain a lot of the code
you will read:

* **`domain/` functions are total.** They never raise on any input shape.
  Malformed input degrades field-by-field (`page → None`, `basis → "unknown"`).
* **"Decision 10 — never raise."** Every I/O step in extraction is individually
  guarded, so one unit's failure degrades *that unit's* fields to well-formed
  null records instead of failing the document.

---

## 2. The stage framework (before any actual stage)

Every ingestion step implements one three-line protocol
([`modules/documents/pipeline/stage.py`](../../backend/src/fdi/modules/documents/pipeline/stage.py)):

```python
class Stage(Protocol):
    name: str
    version: int
    deps: tuple[str, ...]
    async def run(self, ctx: StageContext) -> object: ...
```

A stage is a **near-pure async transform**. It may read upstream artifacts
(`ctx.read("ocr")`), read the source PDF (`ctx.read_source()`), and use injected
services (`ctx.services["ocr"]`). It owns no persistence, no hashing, no
scheduling — all of that is
[`pipeline/step.py::run_step`](../../backend/src/fdi/modules/documents/pipeline/step.py)
(#215, #216), with what one run of a stage is in
[`pipeline/run.py`](../../backend/src/fdi/modules/documents/pipeline/run.py): its key, its
body and its charges. The `stage_run` row exists before the work (`queued`, and sent from
Postgres), a worker claims it under a lease, and the steps it makes due are queued in the
transaction that ends it. Tests run stages one after another with
`tests/support/run_stage.py`, which shares `pipeline/run.py`.

### 2.1 What one run of a stage does, in order

1. **Compute `input_hash`.**
   * Root stage (`deps == ()`): `sha256(document.checksum)`.
   * Derived stage: `sha256("\n".join(dep output_hashes))`.
   * A stage with N deps is queued once all of them are *current* (each ran, and
     nothing above it finished since: `DagResolver.unsettled`, #175). The body reads
     exactly the dep artifacts its key was computed from.
2. **Derive the artifact key:**
   `artifacts/{doc_id}/{stage}/v{version}/{input_hash}.json`
3. **Claim the `stage_run` row** (`queued` becomes `running`, under a lease).
4. **Cache check.** If that key already exists in MinIO → the
   step is done **without executing the body**. This is why re-running
   ingestion is nearly free, and why an LLM/embedding stage never re-bills on a
   second run with identical inputs.
5. **Cache miss** → `stage.run(ctx)` → `validate_finite(body)` (rejects NaN/Inf,
   which are not valid JSON) → `store.put_json(key, body)`.
6. **Usage accounting.** OCR records one `ocr_usage_event` with the page count (in a
   Processing run, with its operation: §4);
   any LLM calls the stage reported to `ctx.services["usage"]` become
   `llm_usage_event` rows. Flushed on **both** the success and failure paths —
   a stage that made 3 calls before erroring on the 4th still billed for 3.
7. **End the row and queue what is due**, in one transaction.

### 2.2 Versioning is the re-run mechanism

Because the key embeds `v{version}`, **bumping `Stage.version` invalidates the
cache for every document that ever ran** — that is how the codebase does
backfills. `IndexStage` v2→v3 is the canonical example: it re-indexed every
document to add `text`/`doc_id` to Milvus metadata *without* re-embedding
anything, because `embedding` artifacts stayed cached.

### 2.3 Staleness and replay

* `GET /docs/{doc_id}/stale` — `DagResolver.stale()` compares recorded run facts
  against current stage versions and expected input hashes. Pure; reads no blobs.
* `POST /docs/{doc_id}/reprocess?from=<stage>` (admins only, as the triggers
  `POST /documents/{doc_id}/<stage>` are: no quota, and no question about the cost) — queues that stage in the Report's
  Processing run (422 for a stage that does not exist); what depends on it follows. If a stage it depends on is not current (its last
  re-run failed, say), that one is queued too, else the chain would wait for
  it forever (`DagResolver.repairs`). An upstream *version bump* alone is not
  such a case: the older artifact is used until that stage is reprocessed.

### 2.4 Celery discipline (`workers/tasks.py`)

Five rules, each closing a measured failure:

1. The task is `def`, never `async def` (Celery reports SUCCESS on an un-awaited
   coroutine).
2. The correlation ID is bound in the **sync wrapper**, before `asyncio.run()`
   (contextvars are copy-in / no-copy-out).
3. The bind is **unconditional**, the clear is in `finally` — prefork reuses a
   process for up to 50 tasks and resets nothing, so a job without an ID
   inherits the previous job's.
4. The DB engine is created **inside** the coroutine, disposed in `finally` —
   a pool built at import is inherited across `fork()` and corrupts silently.
5. The failure handler never masks the cause.

---

## 3. Step 1 — Intake (`POST /documents`, or upload into a Company)

**Route:** [`modules/documents/router.py`](../../backend/src/fdi/modules/documents/router.py)
(`intake_router`, `upload_document`) →
[`modules/documents/services/intake.py`](../../backend/src/fdi/modules/documents/services/intake.py)

The UI uploads through `POST /api/v1/companies/{company_id}/reports`
([`modules/companies/routers/companies.py`](../../backend/src/fdi/modules/companies/routers/companies.py)),
which wraps the same intake, files the Report under the Company (ADR-0020) and
queues `ocr` in the same transaction. The legacy `POST /documents` below does not.

```
multipart file + optional doc_key
  ├─ reject non-application/pdf → 415
  ├─ reject > FDI_MAX_UPLOAD_MB (default 50 MB) → 413
  ├─ checksum = sha256(bytes)
  ├─ dedup: existing row with same checksum? → return it, no re-store
  ├─ store bytes at  documents/{checksum}.pdf   (content-addressed)
  ├─ version = next_version(doc_key)
  └─ INSERT document row → 201 DocumentView
```

**`doc_key` vs `doc_id`.** `doc_id` is a UUID for one uploaded file.
`doc_key` is the stable business identity (e.g. `"TCS-FY2025-26"`), and
`version` increments per re-upload under the same key. Extraction addresses
documents by `doc_key` and always takes the **latest** version.

**Race handling:** two concurrent identical uploads can both miss the dedup
read and collide on `UNIQUE(checksum)`. The loser catches `IntegrityError`,
re-reads, and returns the winner's row rather than failing the request.

**An upload into a Batch** (form field `batch_id`, admins only, #227) queues `ocr` too, but
it waits until the Batch is started. It does not count against the daily upload limit; each
API process stores 4 of them at a time. Reports that FDI holds already are added with
`POST /api/v1/batches/{id}/reports`, or by uploading the same PDF again with `batch_id`
(`batch_refused` in the reply says why one was not). Then only what they lack is made: steps that never
finished or stopped, and sections or lines that `semantic` and `fog_mapping` had to leave
out. What is finished stays, whatever prompt, model or stage version made it. So does a
result with gaps if its prompt, model or version has changed since and its inputs have not:
to fill them would pay for the whole step again (`kept_result` in `pipeline/filling.py`).
While the Batch is a draft or paused, any other request to process one of its Reports gets a
409 that names it, also the free one that follows a corrected Company or Fiscal year. While
it runs, only a request that would add a step that costs money does.

**The spending limit of a Batch** (#228, `services/spending.py`). Before each question to a
model and each PDF, the step asks whether the Batch has room: the limit, without the
`cost_inr` of its runs and the estimates of the PDFs Azure has or may have. Without room the
Batch becomes `paused` with the reason `spending_limit`, once, and the step goes back to the
queue as if it had not begun. What is free goes on. A step that turned out to have to pay is
marked (`error_kind` `spending_limit` on the queued row) and held until an admin has raised
the limit and pressed Resume; that is refused (409, `reason: "spending_limit"`) until the
limit is above what was spent and, if the first of the marked steps in send order is to send
a PDF, has room for that one (`next_to_pay`). Resume of a Batch that a person had paused is
not refused then: the reason becomes `spending_limit`, and what is free goes on. What a PDF
needs is kept with its queued step (`gaps.needs_inr`) until the step is claimed.
`more_needed_inr` in the routes' replies says how much is missing, and the Audit log
(`batch.paused`) the room, the pages and the amount needed. A person's Pause of such a Batch
makes the reason `person`, which holds the free steps too. `estimated_ocr_inr` is what the
PDFs still to be read will cost, also one that is to be read again; one that was never sent
counts as 500 pages.

The limit bounds what FDI has recorded, not the Azure bill: an answer that could not be saved
and a request that timed out may be charged for and are not in the cost. With
more than 2 steps at a time the estimate of one PDF can stop a Batch whose real cost would
have left room; Resume then goes on once that PDF is read.

`GET /api/v1/batches/{id}` shows the Reports 50 at a time (`limit` up to 100, `offset`), in the
order they were added: the cost a Retry would have is worked out from each Report's saved
answers, a file per Report. The counts, the money and the state are those of the whole Batch.
The screen is `/processing/{id}` in the web app (#229).

**`POST /documents` does not start the pipeline.** After it an admin must
explicitly `POST /documents/{doc_id}/ocr`. Everything downstream chains itself
from there. (The Company upload queues `ocr` for you.)

---

## 4. Step 2 — `ocr` (root stage, v5)

**Service:** Azure Document Intelligence, model `prebuilt-layout`, sync SDK call
run via `asyncio.to_thread`. One attempt waits `FDI_AZURE_DI_POLLING_TIMEOUT_S`
(600 s) for the result.
**Input:** the source PDF bytes. **Output:** `normalize_ocr(raw AnalyzeResult)`.

The artifact is a *stable subset* of Azure's `AnalyzeResult` — schema_version 5:

| Key | Contents | Who consumes it |
|---|---|---|
| `pages` | page list (also the OCR billing unit) | costing |
| `paragraphs` | `content`, `role`, `bounding_regions`, `spans{offset,length}` | `normalize`, `structure`, `provenance`, note index |
| `tables` | `cells[{row_index, column_index, content, elements, bounding_regions}]`, `caption`, `footnotes`, `spans` | `structure`, `statements`, note index |
| `sections` | Azure's own `elements` hierarchy | `ast.attach_table_refs` |
| `figures` | caption + regions | `linking` |
| `selection_marks`, low-confidence words | | diagnostics |

**Why spans matter:** `spans{offset,length}` is a character offset into the
document's flattened text. It is the *only* way to separate two notes printed on
the same page (TCS p301 holds note 13(a) at offset 897,095 and 13(b) at 897,486).
Page granularity is provably too coarse.

**Version rule:** bump `OcrStage.version` when `FDI_AZURE_DI_MODEL`, the API
version, or `normalize_ocr`'s schema changes — those define the output.

**What is sent is recorded first** (#222, `documents/services/ocr_operations.py`). Reading a
PDF is one large charge, so each submission has a row in `ocr_operation`:

| `state` | Written | What the next attempt does |
|---|---|---|
| `submitting` | before the PDF is sent | the charge is uncertain: counts it, and sends the PDF once more |
| `accepted` | when Azure has replied, with its token | collects the result; no new charge |
| `collected` | with the end of the step, its usage row and its cost | finds the stored result |
| `uncertain` | when no reply came | — |
| `expired` | when the result is gone: 24 hours after it was sent, deleted, or the reading failed at Azure | — |

- A 429, a 5xx, a lost connection or a timeout **while waiting for the result** never leads
  to a second submission.
- **While sending, the status decides.** 503, 429 and every 4xx mean that Azure did not
  take the PDF, as does a connection that was never made: nothing is charged, and the row is
  deleted. After a 500, 502 or 504, or without a reply, Azure may have taken it: the charge
  is uncertain. A 202 that names its operation is enough, whatever its body. The SDK's own
  resending is switched off, also after a redirect.
- **Once per Report.** `uncertain` and `expired` are counted over the Report's rows. At two
  (`FDI_STEP_ATTEMPTS_UNCERTAIN_CHARGE`) the step stops with `uncertain_charge`. Only a
  person's Retry of `ocr` itself starts the count again (`repeat_allowed`), also one that
  joins an open Retry. A Retry of a later step or an ordinary reprocess does not.
- **When Azure is away** (§7.7). An uncertain charge after a server error or without a reply
  counts for the breaker, so that other Reports wait and do not risk the same. It still uses
  one of the two, and the other waits 15 minutes (`FDI_STEP_RETRY_LONGEST_WAIT_SECONDS`), so
  that a short outage does not use up both. A failure while waiting for a result uses no attempt once the breaker is
  open, and asking again waits with the other steps. A PDF that Azure is still reading when
  the time is up is no outage. If the step stops after 24 hours of outage, what Azure
  accepted is counted as below. Its result is then gone, or nearly: the next request finds
  it `expired`, counts no second charge, and sends the PDF once more.
- **Each charge is counted once**, in `ocr_usage_event` (its id is the operation's) and in
  `processing_run.cost_inr`, in one transaction. Without a result it is an estimate and
  marked `uncertain`: the pages counted in the file, or 500 if that is not possible. It is
  also counted when the step stops with a reading still unfinished at Azure. If that is
  collected later, the usage row gets the real pages and is no longer `uncertain`, and the
  cost is corrected to match. Deleting the Report counts a reading that is not charged yet
  in the same way. The cost is always that of the run that sent the PDF, whichever run
  collects the result.
- **In a Batch the PDF must fit under the spending limit.** The row that says it is being
  sent sets its estimate aside, and under the lock of the Batch's row it is checked that the
  limit is not passed (`_begin` in `services/ocr_operations.py`). Otherwise the row is taken
  back, nothing is sent, and the step waits. A PDF sent a second time is checked too.
- **Two attempts cannot both send.** A Report has one `ocr` step under one lease, which is
  checked just before sending, and a unique index allows one open row.
- The token gives access to the result together with FDI's key. It is not logged or shown,
  and is cleared when the operation ends. If the step stopped while Azure was reading, it
  stays until `ocr` is asked for again or the Report is deleted; after 24 hours it is of no
  use.
- The pages are counted in a process of its own with a limit on time and memory
  (`infrastructure/ocr/page_count.py`), as the file may be made to harm.

---

## 5. Steps 3–5 — Document structure

### 5.1 `structure` (v4) — deps `(ocr,)`

Two jobs:

1. **Drop chrome.** Paragraphs whose canonical role is `HEADER`, `FOOTER`, or
   `PAGE_NUMBER` are removed.
2. **Stitch cross-page tables** (`modules/documents/domain/structure.py::merge_cross_page_tables`) —
   Microsoft's vertical-merge heuristic. A structural guard on column headers
   blocks the known false-merge shape (the "Note 2 Fixed Assets" case). Merged
   tables carry forward `caption`/`footnotes` and record `source_indices`.
3. **Canonicalize every grid** (`modules/documents/domain/table_grid.py::canonicalize_table`):
   expand spanning cells into a full rectangle, and resolve nested/multi-row
   column headers into ONE joined-path convention.

Output: `{schema_version: 3, blocks: [...], tables: [{... , grid: {n_rows,
n_cols, header_row_count, column_headers, grid, cell_regions, cell_pages}}]}`.

The `grid` is the single most important downstream artifact — it is what gets
rendered into the LLM prompt at extraction time (§9.8).

### 5.2 `normalize` (v3) — deps `(ocr,)`

Maps OCR paragraphs 1:1 into the unified schema. Two things it does beyond a
rename:

* Paragraphs that are actually **table cells** (reachable from
  `tables[].cells[].elements`) are re-roled `TABLE_CELL` rather than keeping
  their Azure role — otherwise a cell masquerades as a heading.
* Every block carries `source_index` — its position in `ocr["paragraphs"]`.
  This index is what makes provenance an O(1) lookup instead of a text match.

### 5.3 `ast` (v4) — deps `(normalize, ocr)`

`build_ast` turns the flat block list into `{title, sections: [{heading,
paragraphs, *_source_index(es)}]}`. Table-cell blocks are excluded from section
paragraphs; non-first `title`-role blocks become sections instead of being
discarded. `attach_table_refs` then adds `table_refs: [int]` and `figure_refs`
to each section, derived from Azure's own `sections[].elements` hierarchy.

**The `s{i}` identity is born here.** Section *i* in the AST is node `s{i}` in
the graph, chunk `s{i}` in retrieval, and `{doc_id}:s{i}` in Milvus and the structure graph.
One identity across four stores.

---

## 6. Steps 6–8 — Geometry and basis

### 6.1 `graph` (v3) — deps `(ast, structure)`

Builds a typed node/edge graph: `CONTAINS` (doc→section→paragraph) and
`READING_ORDER` (sibling chain). v3 additionally emits `table`/`figure` nodes
with `CONTAINS` edges from their owning section. Every node carries
`source_index`.

### 6.2 `provenance` (v2) — deps `(graph, ocr)`

For every graph node, resolve the page + bounding polygon of the OCR paragraph
it came from — via **direct index lookup** `ocr["paragraphs"][node.source_index]`,
never a label match. (v1 matched on label text and was ambiguous; the version
bump forced every cached artifact to recompute.)

Output `node_provenance: [{node_id, page, bounding_regions}]`. This is the audit
trail: it is what lets an extracted number be highlighted on the page it came
from.

The same module also carries the **read side** used at extraction time:

* `resolve_chunk_regions(chunk_id)` — geometry behind one chunk;
* `resolve_evidence_regions(evidence_ids)` — union over a field's citations;
* `resolve_field_regions(keywords, …)` — **cell-precise** geometry, split into
  `{current: [...], prior: [...]}` when the field's keywords match a table row.

### 6.3 `basis` (v2) — deps `(ast, provenance)`

(v2, #57: SA 700 auditor's-report, notes and LODR captions anchor too. A
Report may caption its statements plain "Balance Sheet" and name the basis
only in those captions; RIL FY2025-26 did, and under v1 its standalone
statements went unanchored and the whole Report read as consolidated.)

**The problem it solves:** an Indian company with subsidiaries files **two
near-duplicate statement sets** — Standalone (parent only) and Consolidated
(group) — with different numbers for the same line items. Mixing them produces
a balance sheet that does not balance. Measured on RIL FY2025-26: total
non-current assets read from p58 and total current liabilities from p100 — two
different statement sets, out by 998,799.

**Algorithm** (`modules/documents/domain/basis.py::detect_basis_regions`):

1. Walk `ast["sections"]` in order. Classify each heading against
   regulator-mandated, company-invariant SA-700 / Schedule III captions:
   `"consolidated balance sheet"`, `"independent auditor's report on the
   consolidated financial statements"`, and the `"standalone"` counterparts.
   Anchors are **full captions, never a bare "consolidated"** — the bare word
   also appears inside narrative in either section.
2. Resolve each anchor's page via `provenance` (`s{i}` → page). An anchor with
   no resolvable page is skipped.
3. Each anchor opens a region running to the next anchor of a **different**
   basis (exclusive), or the document's last page.
4. **One-basis document** → a single region spanning the document's full
   min/max page, so front matter is covered too.
5. **No anchors** → `regions: []`, `default_basis: "unknown"`.

Output: `{regions: [{start_page, end_page, basis}], default_basis}`.
Verified on the real TCS report: `[standalone 93–143, consolidated 144–185]`.

Read helpers used downstream: `page_basis(artifact, page)`,
`basis_regions()`, `resolve_effective_basis()` (§9.5),
`basis_is_ambiguous()`.

---

## 7. Steps 9–11 — Semantics and the retrieval index

### 7.1 `semantic` (v2) — deps `(ast,)` — **LLM**

One Azure OpenAI call **per AST section**, classifying it into
`BALANCE_SHEET | INCOME_STATEMENT | CASH_FLOW | NOTES | MDNA | AUDITORS_REPORT |
DIRECTORS_REPORT | OTHER`.

Each call is **individually guarded**. Azure OpenAI's content filter rejects
ordinary annual-report paragraphs (POSH / safety-incident / geopolitical-risk
prose are common false positives) with a 400. Failing the whole stage — and so
every downstream stage — over one flagged paragraph on a 1000-section filing is
disproportionate, so a failure degrades *that section* to `OTHER` and logs. The
step is then done with `gaps: {"sections": [headings]}`, and its Processing run ends
`with_gaps`.

A call that fails only for now (429, timeout, 5xx) is asked again in the step's next
attempt, and becomes a gap only if it still fails in the last. Three such failures in
a row end the attempt, the last one too, and no gap is made of them, unless the service
then answers the question below (`documents/pipeline/failed_calls.py`).

Saved answers are not calls, so sections that always fail may have no answer between or
after them, wherever they stand in the Report. Before the attempt fails, or ends with a
failure that nothing was answered after, the step therefore asks one short question more
(`CHECK_HEADING`). Answered, if only by a refusal, the sections are at fault: the attempt
goes on and counts, and the count of three starts anew. The last one ends with the gaps, or
stops the step if more failed than the limit below. Not answered, Azure is away: the step fails and its breaker
(§7.7, "A service that is away") decides. The question is paid for and its answer is not
saved. It is not asked with the breakers switched off, or when the worker lacked memory.

That degradation is bounded (#58, v2): the stage tolerates at most
`max(1, 5% of sections)` failed calls and never a run where every call failed.
Past that it raises, no artifact is stored and the run is marked failed, so an
outage cannot cache an all-`OTHER` artifact forever. Within tolerance the
artifact records `failed_sections`. The prompt and model come from the
prompt/model registry (operation `semantic.classify`, ADR-0025).

Cached on `ast`'s output hash: a second run is a store cache hit that does not
call Azure again, and therefore does not bill again.

**Every answer is saved as it arrives** (#220, `documents/services/paid_calls.py`).
One transaction writes the `paid_answer` row, its `llm_usage_event` and the run's
`processing_run.cost_inr`. Before each call the step looks for a saved answer to the
same request of this Report: prompt name, version and hash, deployment, model,
temperature, heading and snippet. So:

- A worker that is lost repeats at most the call it was in.
- A new prompt or model is asked again. A new price is not.
- An answer in a format that can no longer be read is asked again and replaced. A reply
  that is no label is kept, and its section is a gap, also when the Report is reprocessed,
  until the prompt or the model changes.
- No request is sent, also not as a retry within a call, when the lease was not renewed
  for two thirds of its length. An answer
  that arrives after the step was given to another worker is not saved, and neither is
  its charge: the log line `paid_call.not_saved` has its tokens and cost. The same
  happens when Postgres is away for longer than the lease.
- Answers are deleted with their Report. They hold text of it and are never logged. An
  answer that arrives after the deletion is one that is not saved, as above: at most the
  calls at work at that moment, whose cost is then only in the log.

`fog_mapping` saves its answers in the same way (#221), and tells an outage from a gap in the
same way (`documents/pipeline/failed_calls.py`); its short question is `CHECK_QUESTION`.

**A Retry fills gaps** (#221, `documents/pipeline/filling.py`). A Processing run with
`retry_of` set is a Retry. If it covers `semantic` or `fog_mapping`, and the latest result made
from the same inputs has gaps, the step runs again: what has a saved answer is not asked, what
is missing is, once in that run.

- The new result is stored under a key with `fill:<number of completed runs so far>` in it. The
  one with the gaps stays. `stage_run.input_hash` is the same for both, as the inputs are.
- From then on the newer result is the one for these inputs: reprocessing uses it.
- Without `retry_of` a result with gaps is used as it is. Nothing fills gaps by itself.
- A prompt, model, taxonomy or stage version that changed since makes other inputs: the step
  then runs as for a new result, and asks whatever has no saved answer.
- A result from before answers were saved says how many gaps it has (`unnamed`), and a Retry
  leaves it: filling it would cost as much as all of it.

### 7.2 `chunks` (v4) — deps `(ast, semantic, provenance, structure, basis)`

A pure five-artifact join producing the retrieval unit of work. Two kinds of
chunk:

**Section chunks `s{i}`** — `heading + "\n" + paragraphs`, tagged with
`section_type` (from `semantic`, positionally aligned) and `page` (from
`provenance`).

**Table cards `t{i}`** — ONE card per canonicalized table. A card is a
**LOCATION summary, not the data**:

```
[Note 8 Property, plant and equipment | BS | basis=standalone | note 8 | Rs Crore | page 210]
Columns: As at March 31, 2026 | As at March 31, 2025
Rows: Land; Buildings; Plant and equipment; Computer equipment; ...
```

Three design decisions embedded there, each measured:

* **Card, not rows.** Phase 3a emitted one chunk per table *row* (`t{i}r{j}`).
  That flooded the reranker with same-scored fragments. Replacing ~1985 row
  fragments with ~767 cards cut embedding time from ~18 min to 210 s and *held*
  recall, because the values are fetched at prompt time (§9.8) rather than
  indexed.
* **Row labels come from the DESCRIPTIVE column, not column 0.** Indian
  statement tables lead with a roman-numeral index column (`I.`, `VIII`,
  `XIII.`). Reading labels from column 0 produced semantically empty cards that
  never retrieved. `_label_column_index` picks the column with the most
  *descriptive* cells (>3 chars, containing a space or a lowercase letter — a
  test that deliberately fails multi-char roman numerals). **This one fix lifted
  accuracy 156 → 173/188** and, as a side effect, fixed most of what had been
  diagnosed as "L3 wrong-row/sign" extraction errors — they were a retrieval bug.
* **`basis=` is baked into the card text** via `page_basis`, so no Milvus schema
  migration was needed to make basis searchable. (Since S4, `index` v4 also
  writes `basis` as a filterable Milvus scalar, §7.4.)

Finally a **global exact-text dedup** keeps the first occurrence; ids are never
renumbered, so gaps in `s{i}` are expected and contractual.

### 7.3 `embedding` (v2) — deps `(chunks,)`

Embeds every chunk's `text` with **BGE-small** (`BAAI/bge-small-en-v1.5`,
384-dim, local ONNX/CPU, batch 32). The model is constructed **lazily** on first
`embed()` — otherwise every API lifespan and every worker task would load ~130 MB
of weights even when embedding nothing.

Content-addressed on `chunks`' output hash: a re-run against the same chunks is
a cache hit that does not call the client (proven with a call-counting fake).

### 7.4 `index` (v4) — deps `(embedding, chunks, basis)` — **terminal stage**

Upserts into Milvus, one row per chunk, id `{doc_id}:{chunk_id}`, into the
collection named by `FDI_MILVUS_COLLECTION` (default `fdi_chunks_v3`).

Collection schema v3 carries **both** channels:

| Field | Purpose |
|---|---|
| dense `vector` (384) | BGE similarity |
| sparse vector via **BM25 `Function`** over an analyzed `text` field | keyword |
| scalars: `text`, `doc_id`, `chunk_id`, `heading`, `section_type`, `page` | filter + citation |
| scalars (v4, S4): `basis` (the basis region of the chunk's page, `unknown` outside every region), `kind` (`passage` for `s{i}`, `table` for `t{i}`) | basis/kind filters (ADR-0005) |

Company and Fiscal year are **not** written to Milvus: they can be corrected,
so they resolve to `doc_id`s in Postgres at query time. A new collection is
filled with `fdi-retrieval reindex`; an empty Milvus on a host whose receipts
already exist (a mirror, the laptop overlay) is refilled with
`fdi-mirror replay`.

Two constraints worth knowing: the BM25 Function and the analyzer **must** be
declared at collection creation (Milvus cannot add either to a live collection —
hence the versioned collection name), and `output_fields` must be listed
explicitly because Milvus refuses to output a `SPARSE_FLOAT_VECTOR` under `"*"`.

`doc_id` is written as a filterable scalar because a Stage has no `doc_key`/
`version` — the retrieval layer translates `doc_key/version → doc_ids` through
Postgres before building the Milvus filter.

**Search holds the Report's present chunks and no others** (#223). The stage writes them first and
then deletes the Report's entries that are not among them (`VectorStore.delete_missing`), so
search is never empty meanwhile, and no text of an earlier split stays. Both deletes look up
the entries with "Strong" consistency, to see what was written just before. A worker whose
lease is not safe writes and deletes nothing. One exception: if a worker loses its lease
while its write is on the way, the entries of its older chunks can arrive after the newer
worker has cleaned up. They stay until `index` runs again. Only the collection in use is
cleaned.
A Report indexed before #223 is cleaned when its `index` next runs, which
`fdi-retrieval reindex` asks for.

The artifact is a small receipt (`{upserted: N}`); the write is the point. The receipt of an
earlier run with the same chunks says nothing about what the store holds now, so the step
does its work each time it is asked to (`reuses_result = False`). If
Milvus is unconfigured the stage returns `{upserted: 0, skipped: "vector_store
not configured"}` rather than raising — **an unconfigured optional backend is a
reportable outcome, not a KeyError.**

`index` reaching `done` is the definition of "this document is ready", and
`POST /api/v1/extractions` refuses the Report (**422**) until it does.

### 7.5 Side branches (not read by the extraction engine)

| Stage | v | Deps | Output | Read by |
|---|---|---|---|---|
| `linking` | 1 | `ocr` | figures with captions, footnotes | nothing |
| `ontology` | 2 | `ast, structure` | heading→CanonicalConcept mappings + concept values off table grids | `quality`, `knowledge` |
| `quality` | 3 | `ast, structure, ontology` | AST defects, table shape defects, BS/PL/CF reconciliation checks | `knowledge` |
| `knowledge` | 2 | `semantic, ontology, quality` | one consolidated per-document record | cross-document entity routes (`modules/retrieval/services/entities.py`, `modules/companies/services/crossdoc.py`) |
| `graph_load` | 3 | `graph` | Replaces the Report's rows in Postgres `graph_node`/`graph_edge` (ADR-0026; v3 moved it off Neo4j); ids namespaced `{doc_id}:{bare_id}` (v1 collided every document's `s0` onto the first) | `/documents/{id}/graph/*`, `POST /graph/neighbors` and the agents' structure tools, through the `GraphStore` port (`modules/retrieval/infrastructure/postgres_graph.py`) |
| `issuer` | 3 | `ast, provenance` | the CIN the Report prints, used to file it under its Company (ADR-0003, ADR-0020) | `statement_index`; `company_link`, which files the Report |
| `company_link` | 1 | `issuer` | files the Report under its Company (an effect, §7.6); a receipt: `company_id`, `link_status`, `reason` | `facts` |

The design doc §6.3 proposed removing `linking`, `graph_load`, and the
`ontology → quality → knowledge` loop from the default DAG. **This has not been
done** — they still run, and all but `linking` now have readers.

### 7.6 The facts branch (Financial Object Graph)

These stages turn the statements into the Financial Object Graph (FOG) that the
Financial facts projection reads (ADR-0006/0007). They live in
`modules/facts/stages/`.

| Stage | v | Deps | Output |
|---|---|---|---|
| `statement_index` | 4 | `basis, ocr, structure` | the statement face pages per basis, found by table content |
| `note_index` | 3 | `basis, ocr, structure` | per basis: each note ref → its character-offset window, title and the tables inside it (`build_note_index`; the extraction engine still builds its own note map in memory, §9.6) |
| `fog_objects` | 6 | `note_index, ocr, statement_index, structure` | deterministic FOG objects (lines, values, note links) |
| `fog_mapping` | 11 | `fog_objects` | each line mapped to a Concept: mapping memory → lexical → Azure OpenAI (the only billed FOG stage). A group of lines (a statement or a note) whose call was refused, or failed to the last attempt, is a gap `{"line_groups": [{"basis", "title"}]}`; a failure that may pass is tried again by the step, and an outage is waited for (§7.1). There is no limit to the gaps, but if every call failed by a fault of our own the step fails |
| `fog_reason` | 4 | `fog_mapping, fog_objects` | composition, validation and calibration over the mapped graph |

| `facts` | 1 | `fog_reason, company_link` | stores the Report's Observations and Financial facts (an effect); a receipt: `status`, `reason`, `observations` |

`company_link` and `facts` are **effects** (`documents/pipeline/effects.py`): steps
whose work is a change in Postgres (#217). Like any step they are queued, leased, tried
again and shown as failed. They differ in this:

- They always run. Their stored artifact is a receipt, kept under a key of its own for
  each step, and is never taken for the work.
- One that is asked for by name starts at once, even while the steps before it are being
  made again, and runs again when those finish. It uses an input that is out of date; it
  only fails with `missing_input` when an input was never made, or has gone (§7.7).
- A request for one never makes a step before it run. So correcting a Report read years
  ago costs nothing.
- A Report processed before they existed is not incomplete for want of them, and no other
  request adds them to it, unless it runs `issuer` or `fog_reason` again.

What they write and their `done` are two transactions. A worker lost in between has the
step done again, which changes nothing: filing is idempotent, and a projection of the same
inputs is `unchanged`. The write itself first takes the Report's lock and checks that the
step is still this worker's, so a worker that was given up for lost cannot write over the
result of the next attempt.

`facts` reads the Report's Company and Fiscal year again under that lock. If an Invitee
corrected them while it worked, it starts over with the new ones. The correction
(`PUT /api/v1/reports/{id}/company` or `/fiscal-year`) asks for `facts` in its own
transaction (`facts/requests.py`). While the Report awaits confirmation nothing is stored:
the step is done with the gap `awaiting_confirmation`, the Processing run ends
`with_gaps`, and confirming asks for `facts` again.

**Lock order.** The Report's lock, then its rows, then Companies in id order, then the
claims of the lane. The projection has to lock Companies first, as it recomputes their
facts; it therefore only *tries* the Report's lock, and lets go of everything and starts
again when somebody else holds it. Steps, requests for them and corrections keep to this
order. So does deleting a Report (§8.1).

Outside the steps: `fdi-facts` and the `fdi.project_facts` task (only a log line says when
that one fails).

### 7.7 When a step fails

A failed step is recorded with the kind of failure (`stage_run.error_kind`), told from the
exception and those it was raised from (`documents/pipeline/failures.py`). The kind decides
what follows (`documents/services/retries.py`), in the same transaction:

| `error_kind` | For example | Attempts |
|---|---|---|
| `rate_limited` | 429 | 5 |
| `unavailable` | a timeout, no connection, 5xx, MinIO or Milvus down, any error of Milvus, a deadlock | 5 |
| `worker_lost` | no heartbeat for a lease | 3 |
| `timed_out` | over the step's time limit | 2 |
| `resource` | no memory | 3 |
| `uncertain_charge` | Azure may have taken the PDF, and no result will come (§4) | 2 per Report |
| `code_error` | anything else | 2 |
| `refused` | 400, 401, 403, 404 | 1 |
| `missing_input` | a stored result has gone, or was never made | 1, after making it again |
| `outdated_input` | a result it needs must first be made again | does not count |

- **The next attempt is a new row**, `queued` with a later `available_at`. No worker waits
  with it. The longest waits are 30 s, 2 min, 8 min and 15 min; each is between half of
  that and all of it, and never shorter than the service asked for (`Retry-After`).
- **Attempts are counted per kind**, over the rows since the one with `attempt` 1. Eight
  failures of any kinds stop the step too.
- **Each attempt starts the step from its beginning.** `semantic` then finds the answers it
  has saved, and pays only for the rest. So does `fog_mapping`. `ocr` collects what Azure has
  accepted, and is paid for twice at most without a person (§4). Each test of a service that
  is away (below) is such a start too, beyond the eight.
- **An explicit request** makes a step that waits due at once, and counts from one again.
- **New answers start the count of a lost worker again.** If a step that lost its worker
  had a request answered for the first time in that attempt, the next attempt is number 1.
  So many deploys in a row cannot stop a long `semantic`, and a step that kills its worker
  without getting further still stops.
- **A result that has gone is made again once in a Processing run**, if that is free: not
  `ocr`, and `semantic` or `fog_mapping` only if it had no gaps and the Report has at least
  as many saved answers as calls were paid for to make it. It then cannot pay: a request
  without a saved answer ends the step with `missing_input`. What was made again is kept in
  `gaps` of the failed row. The steps after it run again and find their stored results. A
  paid one among them that was not due anyway (the step that noticed the loss was) uses its
  saved answers, if it has any, or stops, and is paid for only when asked for.
- **`outdated_input` cannot go round**: the step is queued again only when everything it
  needs is current, and each of those steps has a limited number of attempts.
- **A stopped step holds up only what needs it.** When nothing is left to do the run ends
  `stopped` if the Report can neither be searched nor has figures (the last `index` and
  `facts` stored nothing, or never ran), otherwise `with_gaps`. It is `with_gaps` too while
  its Company waits to be confirmed and `facts` has run, as that may still give figures. The
  Report's own status follows the same rule (`domain/usefulness.py`). `processing_run.gaps` names
  the steps: `{"stopped": kind}`, `{"not_made": true}`, or what the step itself reported.

Errors before a step is claimed (MinIO is down, say) use no attempt: its row stays queued,
and is sent again after as long as it has been due by then, between 30 s and 15 min.

**A service that is away** (#219). Azure OCR, Azure OpenAI, MinIO and Milvus each have a
circuit breaker: one row in `service_health` that all workers share
(`documents/repositories/health.py`; the rules are in `documents/domain/health.py`,
what steps do with them in `documents/services/outages.py`).

```
closed --3 failures in a row, or asked to wait over 60 s--> open
open --after 30 s, or as long as it asked--> testing (one step is sent)
testing --the service answered--> closed
testing --it failed--> open, for twice as long as before (at most 10 min)
testing --nobody asked the service--> open, for as long as before
testing --its worker or its message was lost--> another step is sent
```

- **Which steps wait.** Every step needs MinIO. `ocr` also needs Azure OCR, `semantic` and
  `fog_mapping` Azure OpenAI, `index` Milvus (`STEP_SERVICE`). While one of them is away
  its steps stay `queued`, are not sent, and take no place of `FDI_STEP_LIMIT_TOTAL`. A
  claim checks the same, for messages sent before. All other steps go on.
- **What counts.** `rate_limited` and `unavailable` from a service the step needs, also of
  a step that could not start. An answer never counts, however bad: a refusal, a bug, or
  an insert that Milvus turns down. One Report's own fault does not hold up the others.
- **Attempts.** The failures that lead to the opening use one each, at most 3 for one step.
  The one that opens it, a failed test, and a step that was at work when it opened use
  none: the new row has the same `attempt`. But a step that the service had answered before
  it failed always uses one: it may have been paid for, and has to come to an end. Only
  answers of this attempt count, not the saved ones of `semantic` and
  `fog_mapping`. A step that has been due
  for 24 hours uses attempts again: other Reports may close the breaker each time, and the
  rule below then never stops it. `owed_since` keeps since when the
  step is due, as it does for a step that could not start.
- **When it closes.** As soon as the test has an answer of the service, which the worker
  reports with its next heartbeat. It does not have to finish: `semantic` can take hours.
  The failures of a closed breaker are counted from zero only when a step is done.
- **After 24 hours** without the service, a step that was due all that time stops as
  `unavailable`, and its run ends. The relay sees to it, and only between two tests: after
  a pause of its own the service is tried first. An explicit request starts the 24 hours
  again.

`FDI_CIRCUIT_BREAKERS_ENABLED=false` turns all of this off: every failure then uses an
attempt, and no step is stopped for waiting.

Locks: the Report, the step, the claims of the lane, and last the services' rows, in the
order of their names. Nobody who holds one of those waits for anything but the next.

### 7.8 What a person is told, and the Retry (#224)

`GET /api/v1/reports/{id}/processing`, and `processing` of every Report in a list, say what
happened in plain words (spec §9). `documents/repositories/status.py` reads what is on
record for all the Reports of a page at once, `services/report_facts.py` finds the latest
attempt and the latest result of each step over all Processing runs, and
`services/status.py::report_status`, which does no I/O, says it
(`services/report_statuses.py` puts them together). Nothing is written on a read.

- Search is ready once `index`, and the figures once `facts`, has succeeded with something
  usable. While the Report is processed again both stay ready, and `updating` is true.
- Times are in `FDI_DISPLAY_TIME_ZONE` (Asia/Kolkata). A next attempt has a time only if one
  is set; a step that waits for a service has none.
- The technical error text is for admins only, here and in `GET /documents/{id}/stages`.

`POST …/processing/retry` (`services/report_retry.py`) asks, in one Processing run, for every
step that stopped, was asked for and never ran, or has gaps that can be filled. It is refused
with 409 when there is nothing of that kind, or while a run that is no Retry is open. Each
person has 20 a day (`FDI_RATE_LIMIT_RETRIES_PER_DAY`). Pressed twice, both join one run, and
the second press, which asks for nothing more, counts for nothing.

`retry_cost_inr` is shown before (`services/retry_cost.py`), and `retry_cost_basis` says how
it was made. It covers every paid step of what the request will plan (`run_plan`), also one
before the stopped step whose input has changed since.

- OCR: its pages (500 if unknown) times the price, times how often the PDF may be sent.
- Gaps: the average price of one answer, or all of the step if its prompt, model, taxonomy or
  input has changed.
- Any other paid step counts in full. `semantic`: this Report's sections times the average
  price of a call. `fog_mapping`: what it cost this Report before, or else the most it has cost
  for any Report. Never less than one result has cost this Report already. What is read over
  all Reports is kept in the process for 10 minutes.
- What model calls cost is taken from the ledger (`services/model_prices.py`): each result at
  what it cost then, or at what the same tokens cost with the model in use now, whichever is
  more. So a switch to a dearer model shows before the press.
- Null if some of it cannot be told: nothing is on record for the step, its model has no price
  (never shown as 0), or the model in use could not be read. `retry_cost_basis` then has the
  part that is known.

`can_retry` is true when a press would ask for something. That is so during an open Retry too,
once a step has failed again in it. Where it is false, there is no cost.

The press sends back what the person agreed to: `{"accepted_cost_inr": 412.5}`, or
`{"accept_unknown_cost": true}` where the cost was null. Without a body only a free Retry
starts. The cost is worked out again under the Report's lock, and if it is not covered the
answer is 409 with `reason: "cost_not_accepted"` and the new status in `processing`. The other
reasons are `nothing_to_retry`, `being_processed` and `in_batch` (a run of the Batch that is
named is open). `POST /api/v1/batches/{id}/reports/{doc_id}/retry` is the same for an admin,
with the Batch's money (`retry_report` in `services/batches.py`); there `spending_limit` is
one more reason, if a finished Batch has no room and the Retry costs money. What the cost needs from outside the
database (the number of sections, the taxonomy, prompts and models; `services/outside.py`) is
read before the lock, as a worker may be waiting for it. If the Report changed in between so
that this does not fit, the answer is `cost_not_accepted` too, with an unknown cost. One thing stays open: a prompt or model
that an admin publishes after the press and before the step starts still changes the cost.

Progress is counted for `semantic` only. Which lines `fog_mapping` has to ask a model about it
finds out by looking for their Concepts itself, group after group, so there is no total before.

### 7.9 Stopped steps, services and alerts, for admins (#226)

The Processing page (`frontend/components/processing/`) and its routes
(`documents/stopped_router.py`) are for admins: everyone else gets 403.

`GET /api/v1/processing/stopped?kind=&cursor=` lists the steps that stopped, the last one
first (`repositories/stopped.py`). A step is listed by its latest attempt over all Processing
runs, if that failed and no open run has the step still to make. So a step that succeeded
later is not in it, nor one of a deleted Report. A failure from before kinds were recorded is
listed as `unrecorded`. Nothing is retried by being listed. A step that a draft or paused Batch
has in its plan is left out on purpose: the Batch makes it once it goes on. The technical error is shown
without the keys and passwords found in it and cut at 2,000 characters
(`services/technical_text.py`); it may still quote the Report, and is not logged again.

`POST /api/v1/processing/stopped/retry` takes `step_ids` or a `kind`, and retries their Reports,
100 at most (`services/stopped_steps.py`). A Report is retried as a whole, as on its own page.

- `GET …/stopped/retry-cost` first says for how many Reports something would be asked, what
  that costs together, and for how many it is not known. The press sends these numbers back
  (`accepted_cost_inr`, `accepted_unknown_cost`) and the `step_ids` it got, one for each Report
  counted. So a Report that stopped after the cost was shown is not started. A Report that
  cannot be looked at because of an error is in `not_now`, and the others keep their cost.
- Each Report has a transaction, a lock and an Audit event of its own. Its cost is worked out
  again under the lock and taken from what is left of the accepted sum. One that no longer
  fits is `cost_not_accepted`; no more is ever started than was accepted.
- The answer says for each: `started`, `added` (steps were put into a Retry that was open),
  `joined` (that one had them all), `nothing_to_retry`, `being_processed`, `in_batch`,
  `cost_not_accepted`, `gone` or `failed`. None of them undoes another.
- A Report in an unfinished Batch is left to it (`in_batch`). One whose Batch has finished gets
  an ordinary run, outside that Batch and its spending limit. `from_batch` says how many, and
  the page tells it before the press. A Retry that the Batch is to pay for is asked for there.
- One press counts as one of the admin's 20 Retries of the day, however many Reports it is for,
  and as none if it asked for nothing. If the press breaks off, what was started is sent and
  the press counts.

`GET /api/v1/processing/services` shows the breakers of §7.7. `unavailable_since` and `retry_at`
are given only between two tests. `not_tried` means that the time for the next test has come and
no step has made it: the service may be back.

The relay checks three alerts with the others, once a minute (`agents/runtime/ops.py`, over the
functions of `documents/services/processing_health.py`):

| Alert | Holds while | Setting |
|---|---|---|
| `stopped_steps` | a step stopped in the last 24 hours and was not retried | `FDI_ALERT_STOPPED_STEPS_HOURS` |
| `service_unavailable` | a service has been away for over 5 minutes, and is being tried or waited for | `FDI_ALERT_SERVICE_UNAVAILABLE_SECONDS` |
| `processing_backlog` | nothing has moved for an hour, see below | `FDI_ALERT_PROCESSING_WAIT_SECONDS` |

`processing_backlog` has three causes, each enough by itself:

- `cannot_start`: a worker tries a step again and again and cannot start it, as when MinIO
  refuses the key, and it was first due over an hour ago.
- `worker_gone`: a step is running, and its worker gave no sign of life for an hour.
- `standing_still`: a step has been due for over an hour, there is a place for it
  (`FDI_STEP_LIMIT_TOTAL`, or the limit of its lane), and no step at all, or none of its lane, has
  started within the hour. A Batch's step has a
  place only within the share of Batches, one less than that limit and at least one.

So a long queue is no backlog while steps start or all places are taken. Nor is what waits for
the time of its next attempt, for a service that is away, or for a Batch that is a draft or
paused. At a Batch's spending limit that is every step that may have to pay; its free steps do
count.

Each alert is sent once. It is sent again if another step stops, another service goes away, a
cause of the backlog is added, or it had cleared. An alert names no Report and has no technical
text.

### 7.10 A request that is sent again (#231)

A request that starts work can carry an `Idempotency-Key` header (1 to 128 of `A-Z a-z 0-9 . _ : -`,
else 422). The same person, route and key within 24 hours get the first answer again, with the
header `Idempotency-Replayed: true`, and nothing is started, charged to a quota, audited or
queued. The same key with another path or body is refused with 409
(`reason: "idempotency_key_reused"`). Without the header nothing differs from before, and the
table is not read. `modules/jobs/idempotency.py` says how a route takes part.

- **Routes:** `/ask`, `/eval`, creating a Conversation, a message in one or in a Research
  session, `/research-reports`, starting and retrying an extraction, the eval of a draft in the
  registry, resuming an Agent run, the Retry of a Report (from its page or a Batch), creating
  and starting a Batch. Uploads need no key: the checksum does it. The Retry of many stopped
  steps (§7.9) takes none: each Report has a transaction of its own, which one key cannot cover,
  and sent again it joins what is open.
- **At the same moment:** the row in `idempotency_key` is the first thing the request writes, in
  the transaction of the work. The second waits for whoever has the key and then has the stored
  answer. If that takes more than 5 seconds it gets 409 with `reason: "request_in_progress"` and
  `Retry-After`. If the first fails or its process dies, nothing was stored, and the second does
  the work; a third waits for that one, for up to 5 seconds again. Who waits holds a database
  connection, so at most 4 requests of a person wait in one API process, and a further one gets
  the 409 at once.
- **What is stored:** only the answer to what was accepted, also by a press that joined a Retry
  that is open. After a refusal (`cost_not_accepted`, a quota, a validation error) the key is free.
  The answer is from then: a replayed status is that of the first press.
- **Locks:** the key comes before every lock of §7.7, and a request takes one, so nobody who holds
  one of those waits for a key. The relay deletes old keys every hour and skips any that is held.
- **The screens** use `useSendOnce` (`frontend/lib/sendOnce.ts`): one key per press, the same again
  while its answer is missing (no reply, a 5xx, 401, 408, `request_in_progress`), until 5 minutes after it last failed.
  After an answer or a refusal, or for other content, such as a cost that is accepted anew, it is
  another one.

### 7.11 The test stage

`ping` (v1, no deps, `modules/documents/stages/ping.py`) is a registered root
stage used by `POST /ping-job` to exercise the stage machinery end to end. It
is not part of a Report's ingestion.

### 7.12 Two lanes (#232)

Off by default: every step counts against `FDI_STEP_LIMIT_TOTAL` and goes to the queue
`celery`. With `FDI_SPLIT_LANES=true` there are two lanes
([`domain/lanes.py`](../../backend/src/fdi/modules/documents/domain/lanes.py)):

| Lane | Steps | Queue, and its worker | Limit |
|---|---|---|---|
| Azure | `ocr`, `semantic`, `fog_mapping` | `fdi.azure`, `azure-worker` | `FDI_STEP_LIMIT_AZURE` (2) |
| the others | every other step | `fdi.steps`, `worker` | `FDI_STEP_LIMIT_STEPS` (2) |

The dispatcher, the claim, the share of Batches (one place fewer than the limit, in each
lane) and the alert `processing_backlog` all count by lane. A step's lane follows from the
step, not from the queue its message is in, and one lock covers both lanes: so the setting can
change while steps are queued, and processes that disagree about it for a moment do no harm.
`worker` always reads `celery`, and the queues no other worker reads (`workers/app.py`).
Switching: [Two lanes](../operations/report-processing.md#two-lanes).

---

## 8. What ingestion leaves behind

For one document, after a full run:

```
MinIO   documents/{checksum}.pdf
        artifacts/{doc_id}/ocr/v5/{hash}.json
        artifacts/{doc_id}/structure/v4/{hash}.json
        …one per stage…
        artifacts/{doc_id}/index/v4/{hash}.json
        schema/field-extraction-schema.json          (only if PUT /schema was used)
        extractions/{doc_id}/v2/{schema_hash}.json   (old: written only by the
                                                      routes retired in #62)

Postgres  document row (id, checksum, doc_key, version, filename, byte_size)
          stage_run rows (stage, version, input_hash, output_hash,
                          artifact_key, status, error, correlation_id)
          ocr_usage_event / llm_usage_event rows, ocr_operation and paid_answer rows
          graph_node / graph_edge: the structure graph, namespaced ids
            (ON DELETE CASCADE from document, ADR-0026)
          the Report's Company link (from `issuer`) and, once `fog_reason`
            and `issuer` are done, its Observations and Financial facts
          field_read rows, once an Extraction run has read it

Milvus    fdi_chunks_v3 (FDI_MILVUS_COLLECTION): one row per chunk,
          dense + BM25 sparse + basis/kind scalars
```

Inspect any of it: `GET /documents/{doc_id}/stages`,
`GET /documents/{doc_id}/artifacts/{stage}`.

### 8.1 What deleting a Report leaves behind (#223)

Its Processing runs, without the Report's id but with the file name and the cost, an open one
closed as `cancelled` (a Batch's run keeps the id as plain text in `batch_doc_id`, so that
its Batch still counts the Report once); its audit events; and its usage rows, which name neither the Report nor
a step any more. The admins' totals and an Invitee's daily spend therefore never shrink. In
the cost by document a deleted Report no longer appears.

Everything else goes, also while a step is at work
([`companies/services/filings.py`](../../backend/src/fdi/modules/companies/services/filings.py)):

1. Before any lock, as both can take long: MinIO is asked whether it answers, and the search
   entries are deleted. If either is away the deletion is refused. Nothing that costs money to
   make again is deleted before the commit: if the deletion fails, the Report stays with all
   its stored results. At worst its search entries are gone, which
   `POST /docs/{doc_id}/reprocess?from=index` writes again for free.
2. In one transaction: the Report's lock, its row, and the Companies whose Financial facts
   come from it, in this order. Then a reading Azure may still charge for is counted, the run
   is closed, the usage rows are detached, and the rows are deleted. Holding the row makes
   whoever records usage outside the steps (an extraction) wait: it then records it without
   the Report. The Companies are locked because another Report's projection deletes and makes
   the same facts again, and the two would deadlock.
3. After the commit: the files under `artifacts/{doc_id}/` and `extractions/{doc_id}/`, with
   what a step stored until then; the PDF; the search entries once more; and the Company's
   facts are derived again. Files that cannot be deleted now are only
   logged (`report.files_may_be_left`, `report.vectors_may_be_left`), as the Report is gone.

A step at work finds no row to end, as if it had lost its lease. It writes no row, and if the
Report is really gone it removes what it may have stored since (`pipeline/leavings.py`). That
can never touch the same PDF uploaded again, which is a Report with another id.

Something stays behind without a log line in two cases: the API is killed between the commit
and the deletion of the files, or the reply to the commit is lost, which leaves all of them;
and a worker is killed between storing something and looking. Nothing of an existing Report
refers to it. The audit event
`report.deleted` has the id and the `checksum` of each deleted Report, from which the
[operations page](../operations/report-processing.md#what-is-not-covered) finds such files.

The PDF is stored by its checksum, and at most one Report has it. Storing it with the
Report's row, and deleting it after looking for such a row, happen under a lock on the
checksum: an upload of the same PDF at that moment waits, and stores it again.

---

## 9. Extraction — `POST /api/v1/extractions`

**Route:** [`modules/extraction/routers/extractions.py`](../../backend/src/fdi/modules/extraction/routers/extractions.py)
**Run:** [`modules/extraction/services/runs.py`](../../backend/src/fdi/modules/extraction/services/runs.py),
[`execution.py`](../../backend/src/fdi/modules/extraction/services/execution.py)
**Engine:** [`modules/extraction/services/extractor/`](../../backend/src/fdi/modules/extraction/services/extractor/)
(`orchestrator.py`, `batching.py`, `prompting.py`)
+ [`modules/extraction/domain/extractor.py`](../../backend/src/fdi/modules/extraction/domain/extractor.py)

Request: `{schema_id, version?, report_ids, field_ids?, force_field_ids?, use_draft?}`.
The route checks the preconditions below synchronously, then queues a **job** of
kind `extraction` and answers **202** `{run_id, job_id, correlation_id, status}`. A
Celery worker (`fdi.run_job`, queue `celery`) runs it — it is not a stage, has no
`stage_run` row, and can take minutes. Poll `GET /api/v1/extractions/{run_id}`; the
values are at `.../results`, one Report's record at `.../reports/{doc_id}/record`.

> **Retired (#62, 2026-12-29):** `POST /extract/document` and
> `POST /factsheet/document` ran this engine over the configured schema *document*
> (§9.2). Both now answer 404. Their old jobs still list and open; one still queued
> ends `failed` with a message naming this route.

### 9.1 Preconditions

1. Every `report_ids` entry exists, else 404.
2. Its `index` stage is `done`, else **422**. Without this check every unit's
   search legitimately returns nothing and extraction would succeed with a
   well-formed null for every field — indistinguishable from "this company
   reports nothing".
3. `extractor_client` configured (`FDI_GPT_ENDPOINT`/`FDI_GPT_KEY`), else 503.

### 9.2 The configured schema document (not what a run reads)

A run reads a stored schema version from Postgres. The older schema **document**
is still loaded by the FOG stages (`fog_mapping`, `fog_reason`), the Financial
facts projection, `fdi-facts` and the registry's FOG eval.
`load_schema(store, seed_path)` is **read-through**:

* if `schema/field-extraction-schema.json` exists in MinIO → use it (source
  `"store"`);
* else read the on-disk seed (`FDI_EXTRACTION_SCHEMA_PATH`, default
  `docs/architecture/field-extraction-schema.json`) — source `"seed"`.

While MinIO is away, `fog_mapping`, `fog_reason` and `facts` do not begin: they are
sent again later and use no attempt (`_step_services`, `workers/tasks.py`). If it refuses to
give the document (`AccessDenied`) they begin and stop at once, as `refused`. Without a
document, or with one that is damaged, they fail as `unavailable`, which uses
attempts, and stop (`facts/stages/taxonomy.py`). The other stages do not need it.

The on-disk file is an **immutable seed**: the Dockerfile COPYs it into the
image, so an in-container write vanishes on the next `up` or leaves each replica
with a private schema. `PUT /schema` writes the bucket copy; its content is part
of those stages' cache keys, so their next run uses the new document, no redeploy.

The seed is **v3.2.0 — 15 modules, 17 Retrieval Units, 190 extractable fields**,
none of them tagged; the FOG maps concepts only from a tagged (v4.x) document
saved with `PUT /schema` or set as the seed.

### 9.3 Schema → `FieldSpec`s

A run turns each Field of its schema version into a `FieldSpec`
(`modules/extraction/services/views.py::to_engine_fields`). `parse_field_specs(schema)`
does the same for a schema document and now serves only `/schema`'s field counts:
it flattens `modules → retrieval_units → fields` (recursing into v4's **nested**
group nodes) into a flat `list[FieldSpec]`.

Rules applied while flattening a document:

* a node with a non-empty `fields` list is a **group** → recurse, emit nothing;
* `origin == "derived"` → skipped (it is computed, not extracted);
* `retrieval_query` is read off the **unit** (field-level fallback);
* `keywords` = the field's `aliases` **then** the unit's `locator_keywords`,
  order-preserving deduplicated — a duplicate would silently dilute
  `keyword_overlap`, which divides by `len(keywords)`;
* `basis_preference` is read off the **unit**, never the field (basis is a
  property of a whole statement, not a line), defaulting to `"standalone"`;
* `note_aliases` — report-side label variants inherited from the field's parent
  **concept**. A taxonomy leaf ("Buildings") almost never matches a report label
  ("Property, plant and equipment"); without this bridge only **4 of 402** v4.1
  leaves resolved a note at all.

### 9.4 Cache

Every answer is an immutable `field_read` row, keyed per Field (ADR-0004): Report
version × Field × definition hash × retrieval version × prompt version × model. A
fresh read is reused with **zero retrieval and zero LLM calls**; only missing,
stale, previously failed or forced Fields are read.

### 9.5 Read three artifacts ONCE, and resolve basis for the whole document

`provenance` (geometry), `structure` (geometry + table rendering), `basis`
(scoping) are read once per Report — with 190–402 fields, a per-field read
would be hundreds of MinIO round trips.

Then `group_fields_by_unit(fields)` → `UnitSpec`s (order-preserving; a blank
`unit_id` becomes its own singleton), and:

```python
preferred        = units[0].basis_preference          # "standalone"
effective_basis  = resolve_effective_basis(basis_artifact, preferred)
```

**Basis is resolved once, per document — not per unit.** The per-unit fallback
("if filtering to the preference would empty this pool, keep it unfiltered") is
correct in isolation and wrong in aggregate: on a consolidated-only filing it
lets one unit filter to standalone while its neighbour falls back to
consolidated. That is exactly the RIL mixing described in §6.3. Resolution:
honour the preference when the document *has* that basis; otherwise adopt the
basis it does have (widest region wins).

### 9.6 Build the note map (per basis, once)

This is the deterministic half of retrieval, and the newest major addition.

**The insight:** a statutory balance sheet prints its own navigation.

```
Property, plant and equipment | 8(a) | 8,259
Cash and cash equivalents     | 6(c) | 1,833
```

That reference is a **fact, not a guess**. Similarity search cannot find the PPE
schedule from the word "Land" — the label is generic and the schedule sits ~30
pages away. Measured on TCS: ~50 taxonomy leaves were null purely because
retrieval never reached the note.

`note_map_for(ctx, basis_artifact, preference)` (in `batching.py`):

1. Read the `ocr` artifact (paragraphs + tables).
2. `basis_bounds(basis, preference)` → the page span of that basis region.
   **Scoping is mandatory**: a report with both bases has two "note 8", and an
   unscoped index resolves a reference to whichever came first.
3. `find_statement_pages(paragraphs)` trims the tail — the **AGM notice** that
   follows the statements restarts its own `1)`, `4)`, `7)` numbering and would
   collide.
4. **Find face pages by table CONTENT, not by heading.** `_face_pages` scores
   every table against the line names Schedule III mandates
   (`STATEMENT_ANCHORS`: `total assets`, `revenue from operations`,
   `profit before tax`, …), requiring ≥3 distinct anchors. Heading matching
   returned 5 pages for TCS — three of them contents/segment pages with no face
   — and could not say *which* statement it had found. Content scoring returns
   exactly the consolidated and standalone faces, **typed**. Headings remain the
   fallback when nothing scores.
5. `build_note_map(paragraphs, tables, face_pages, page_lo, page_hi)`:
   * scan `sectionHeading` paragraphs → `8) Property, plant and equipment`
     (top level) and `(a) Investments` (sub-note, inheriting the open number);
   * read `label → ref` pairs off the face tables;
   * **the face table is authoritative for the number.** On TCS the `8)` heading
     was never emitted as a `sectionHeading`, so its sub-notes `(a)..(f)`
     inherited the previously-open note 7 (Leases) — PPE was filed as `7(a)` and
     a lookup of `8(a)` would have confidently returned the **wrong page**.
     When a ref does not resolve against the heading index, the face row's
     *label* is matched to a sub-note heading's *title* and rebound under the
     face's ref. This lifted resolvable references 75% → 95% and note recovery
     80% → 100%.

Result: `NoteMap{by_ref, by_label, unresolved}` with `pages_for_label(label) →
[pages]`.

### 9.7 Per unit: retrieve

For each `UnitSpec` (`extract_unit` → `read_unit`):

```
top_k = unit_top_k(n_fields) = max(20, min(60, n_fields*2 + 10))   # big units get a bigger pool
pool  = _pool_checked(query=unit.retrieval_query, k=top_k*2, basis=effective_basis)
```

Since S4 the pool comes through the **Retrieval service**
([`modules/retrieval/services/unified.py`](../../backend/src/fdi/modules/retrieval/services/unified.py),
`RetrievalService.retrieve`), the same hybrid path, scope enforcement and basis
filtering the research agent uses: a `RetrievalRequest` scoped to this
`doc_id` and the effective basis, path `hybrid`. With a basis preference the
pool arrives basis-correct from Milvus (the `basis` scalar); if the preferred
basis has **no** candidates at all, the engine asks again unfiltered — an
explicit engine decision, never a silent widening inside the service. A
degraded retrieval is an error for the unit, not "nothing found".

The hybrid path calls **`hybrid_search`**
([`modules/retrieval/services/search.py`](../../backend/src/fdi/modules/retrieval/services/search.py)),
which runs two channels over the same query and filters, each over-fetched 3×:

* **BM25** — `query` passed as **raw text**; Milvus tokenizes and scores
  server-side against the analyzed `text` field. (This replaced a Postgres
  `plainto_tsquery` channel that ANDed every lexeme and therefore returned
  **zero** hits for any sentence-shaped query.)
* **Dense** — embed the query with BGE and search Milvus. Every scope filter
  (`doc_id`s, `basis`, `kind`, `section_type`) is applied in the store as a
  Milvus filter expression (`_scope_filter`), for both channels.

Then **Reciprocal Rank Fusion**: `score = Σ 1/(60 + rank)` over both lists,
identified by `{doc_id}:{chunk_id}`, ties broken deterministically by that
string, richest citation kept. A chunk found by both channels routinely
outranks one found by only one.

*Measured:* dense-only answer-in-context recall 138/196 = 70.4%; hybrid
179/196 = **91.3%**. `RU_COMPANY` went 0/9 → 7/9.

The pool is over-fetched **relative to** `top_k`, not fixed — the filters run
*between* pooling and reranking, so a fixed 60 against an adaptive `top_k` of up
to 60 would leave big units with fewer post-filter candidates than `top_k`.

### 9.8 Per unit: filter, inject, rerank, render

**(a) `filter_candidates`** — drop whole-table chunks for units with no
numeric/list field, so short narrative paragraphs are not crowded out by
numeric schedules sharing a keyword. (`list` counts as table-needing: AOC-1
subsidiary disclosures *are* tables.)

**(b) `_filter_by_basis`** — drop candidates whose `page_basis` is the
**opposite** of the effective basis. `"unknown"` (front matter, unrecognized
tables) is always kept; `"both"` keeps everything.

> **Graceful fallback, with a recorded scar.** If filtering would drop *every*
> candidate, the unfiltered pool is kept. Refusing this fallback was measured on
> TCS: correct fields fell 19/24 → 9/24 and filled 125 → 71, taking every
> headline total to null. Extracting from the only basis present beats returning
> nothing. The comment in the code says the honest thing: *retrieval, not this
> filter, is the place to enforce basis.*

**(c) Note-follow injection** — **after** the filters, deliberately: these pages
were resolved from a printed reference, so no similarity or basis heuristic may
discard them.

```python
note_pages = ∪ over unit.fields of note_map.pages_for_label(field_name, *note_aliases)
injected   = chunks on those pages, score = 1000.0, source_tool = "note", capped at 12
scoped     = injected + scoped
```

Every alias contributes — a concept legitimately spans more than one note
(advances sit in "other assets", interest receivable in "other financial
assets"), so taking only the first match drops real evidence. The cap stops a
long schedule crowding out the search pool; the score of 1000 guarantees
reranking cannot drop a fetched note.

**(d) `rerank_candidates`** — model-free blend:
`score + 1.0 × keyword_overlap(text, keywords)`, stable-sorted descending,
truncated to `top_k`.

**(e) `_render_table_candidate`** — for each surviving **table card** `t{i}`,
fetch `structure["tables"][i]["grid"]`, run `repair_headers` (Azure DI collapses
real headers into `"Details, Details, Details"`), and replace the card's text
with a **GitHub-flavored markdown table** carrying the card's identity line.
Section chunks are untouched; any failure leaves the card's location-summary
text intact.

This is the step that turns a location summary back into data:

```
[Balance Sheet | basis=standalone | page 133]
| Particulars | As at March 31, 2026 | As at March 31, 2025 |
| --- | --- | --- |
| Total equity | 10901.47 | 9812.33 |
| Current tax  | 560.00   | (22.55)  |
```

### 9.9 Per unit: as few LLM calls as its size allows

`build_unit_messages(unit, prompt_candidates)` — **"retrieve once, extract
many"**. The response is a JSON object **keyed by `field_path`** (globally
unique, unlike `field_name`).

JSON mode does not guarantee that every requested key comes back, and on the
194-field Profit and Loss unit most often did not
([measurement](../groundtruth/extraction-20261229/README.md), #184). So
([`domain/batches.py`](../../backend/src/fdi/modules/extraction/domain/batches.py)):

* a call asks for at most `FDI_EXTRACTION_MAX_FIELDS_PER_CALL` fields (110: of
  the standard groups only Profit and Loss is split, into 91 + 103), cut where
  the fewest formulas are divided;
* the fields the replies left out are asked for again, together, at most
  `FDI_EXTRACTION_FOLLOW_UP_ROUNDS` times (2), stopping after a follow-up round
  that answers nothing. A call that *failed* is not repeated: the model-call
  policy already retried it;
* every call gets the same context; retrieval is not repeated. The field list
  is sent once per field asked, the context once per call;
* each call is billed as its own ledger row, and its answers are committed
  before the next call starts. A field no round answered is stored `failed`;
* the call runs in a thread, so the job's lease heartbeat keeps running, and
  no call starts once the lease is lost. `POST /extractions/plan` returns
  `model_calls` and `max_model_calls`.

The system prompt is the shared rule block, and every clause in it closes a
measured miss:

| Rule | The failure it closes |
|---|---|
| Only the given context, never prior knowledge of a company | hallucinated well-known figures |
| First column = current year, second = prior-year comparative | reading the comparative as the answer |
| Prefer the PRIMARY statement over a note that restates it | duplicate figures disagreeing |
| Parentheses mean NEGATIVE — `(12.97)` is −12.97 | sign errors |
| Recognize label synonyms ("closing cash balance" = "Cash and cash equivalents") | vocabulary drift |
| Return the number exactly as printed; do not rescale | ×10 unit bugs |
| Indian digit grouping: `3,785` is 3785, `1,10,270` is 110270 | **the comma bug** — `8,685` was read as `8.685` → `8` |
| Not dual-period → return only the current year | prior-year leakage |

Azure OpenAI is called in **JSON mode**, `temperature=0`.

### 9.10 Assemble

`assemble_unit_results(unit, raw, ranked)` produces one output-contract record
per field, in unit order, looking each up by `field_path` then `field_name`:

```json
{ "field_name": "...", "tag": "...", "origin": "extracted",
  "value": <scalar | {current, prior} | null>,
  "source": {"page": int|null, "snippet": str|null, "evidence_ids": [...]},
  "confidence": 0.0-1.0,
  "answered": true|false }
```

Every missing/malformed key falls back to the top-ranked candidate, so a garbled
response still yields well-formed records.

**`answered` is a deliberate distinction.** A field the model returned as `null`
("this document does not report it") and a field it never returned a key for
("the batch dropped it") are different facts. Collapsing them hides our own
recall loss: a 76-field unit gets the same 60-candidate budget as a 25-field
one, so deep leaves fall out silently and afterwards read as though the company
simply had nothing to disclose. Coverage can now separate **absent** from
**missed**.

### 9.11 Restore order, attach geometry, persist

* Order is restored positionally via a per-identity queue (a plain `{id(f): i}`
  dict breaks when the same `FieldSpec` object appears twice).
* `_attach_regions` adds `source.bounding_regions = {current: [...], prior: [...]}`
  — cell-precise when the field's keywords match a table row, else the
  whole-table/whole-section fallback.
* Each call's answers are stored as `field_read` rows and committed before the next
  call starts (`orchestrator.py`), so a crashed run keeps what it paid for.
* `build_extraction_record` builds the scoring record served by
  `GET /api/v1/extractions/{run_id}/reports/{doc_id}/record`.

### 9.12 The one non-obvious failure mode, recorded in the code

Usage bookkeeping has its own guard **and its own rollback**. A failed telemetry
insert poisons `ctx.session` — which `hybrid_search` shares. One failed insert
therefore silently killed retrieval for every **later** unit in the document:
TCS fell 125 → 71 filled and 19 → 9 correct, deterministically, early units fine
and the rest empty. Costing is bookkeeping; it must never take extraction down.

---

## 10. The audit layer (retired)

`POST /factsheet/document` ran the whole schema document through the engine and
layered derivation, ratios, validation, calibration, coverage and an XBRL export on
top. It was retired in #62 (2026-12-29) with the code only it used
(`derivation.py`, `ratios.py`, `xbrl.py`, `fog/formula.py`, the factsheet bundle).
What still runs, inside `fog_reason` and the Financial fact service (§7.6):

1. **Composition** — totals from the schema's declared formulas (`fog/compose.py`);
   Metrics from the Calculation engine (`calculation.py`, ADR-0007).
2. **Validation** — three families, each fully traceable (rule, tags, expected vs
   actual, delta, tolerance, severity): *reconciliation* (reported total vs
   sum-of-parts), *identity* (Assets = Liabilities + Equity, seeded as `warn`),
   *domain* (a negative reported total wants a human).
3. **Confidence calibration** — `calibrate()` folds validation outcomes into
   bands: high / needs_review / low / failed.
4. **Coverage** — against the schema's tag list: found / derived / genuinely
   absent, over the rows `factsheet.py::rows_from_schema` reads.

---

## 11. Running it end to end

Every route except `POST /auth/*`, `GET /health` and `GET /ready` needs a
Bearer access token (ADR-0002), and there is no self-signup: create a user with
`fdi-admin` first. The access token lasts about 15 minutes; log in again when a
call returns 401.

```bash
# 0. stack (from the repo root; --env-file .env is required with -f docker/compose.yml)
dc() { docker compose -f docker/compose.yml --env-file .env "$@"; }
dc up -d                       # add --profile ui for the frontend on :3000
dc exec api fdi-admin create-user --email you@example.com   # prints the password once
dc exec api fdi-admin grant-admin --email you@example.com   # only an admin may start a paid step by name (403 otherwise)

# 1. log in
T=$(curl -s -X POST localhost:8000/auth/login -H 'content-type: application/json' \
      -d '{"email":"you@example.com","password":"<printed password>"}' |
    python -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
AUTH="authorization: Bearer $T"

# 2. ingest (legacy route; the UI uses POST /api/v1/companies/{id}/reports,
#    which also starts the DAG)
curl -s -X POST localhost:8000/documents -H "$AUTH" \
     -F file=@TCS-annual-report-FY2025-26.pdf \
     -F doc_key=TCS-FY2025-26
# -> {"id": "<doc_id>", "doc_key": "...", "version": 1, ...}

# 3. start the DAG (everything else chains itself)
curl -s -X POST localhost:8000/documents/<doc_id>/ocr -H "$AUTH"

# 4. watch
curl -s localhost:8000/documents/<doc_id>/stages -H "$AUTH"
#    wait for  index: done

# 5. extract (queued: 202 with a run_id)
curl -s localhost:8000/api/v1/extraction-schemas -H "$AUTH"    # pick a schema id
curl -s -X POST localhost:8000/api/v1/extractions -H "$AUTH" \
     -H 'content-type: application/json' \
     -d '{"schema_id":"<schema_id>","report_ids":["<doc_id>"]}'
curl -s localhost:8000/api/v1/extractions/<run_id> -H "$AUTH"          # until "succeeded"
curl -s localhost:8000/api/v1/extractions/<run_id>/results -H "$AUTH"  # the values

# cost
curl -s localhost:8000/documents/<doc_id>/cost -H "$AUTH"
```

If you keep a local `docker/compose.override.yml` that remaps host ports, add
it as an extra `-f` and use the remapped API port instead of 8000.

Swap the FOG's schema document without a redeploy: `PUT /schema` (validated by
`validate_extraction_schema` — the gate exists to reject a schema that parses to
**zero** fields, which would leave its readers a silent no-op), then re-dispatch
`fog_mapping`, which can make paid model calls.

**Rough cost/time for one ~300-page report:** OCR is one Azure DI call billed per
page; `semantic` is one LLM call per AST section (the dominant LLM cost, cached
forever); `fog_mapping` calls Azure OpenAI only for lines that mapping memory
and lexical matching cannot map; embedding ~210 s on CPU; extraction is one or
more LLM calls per Retrieval Unit (§9.9).

---

## 12. What is live vs what is designed but not wired

**Live and exercised end to end:**
all 22 ingestion stages (§4–§7; plus the test stage `ping`) · hybrid
(BM25 + dense) retrieval through the Retrieval service · basis regions and the
`basis` Milvus scalar · document-level basis resolution · table cards +
markdown rendering · note-map construction and note-follow injection ·
content-anchored face-page detection
(`modules/facts/domain/fog/statements.py` via `_face_pages`) · unit-batched
extraction as a queued job · geometry attachment · extraction caching ·
costing · the cached note and statement indexes
(`note_index`, `statement_index`, §7.6) · the FOG stages and the Financial
facts projection (§7.6), which use the push-model mapper, mapping memory and
bounded candidate sets (`modules/facts/domain/fog/mapping.py`, `memory.py`,
`concepts.py`) and partial-sum composition (`fog/compose.py`).

**In `modules/facts/domain/`, unit-tested, but NOT reachable from any route or stage yet:**

| Module | What it does | Status |
|---|---|---|
| `fog/note_plan.py` | `plan_from_face` → `build_note_prompt` → `read_note_reply`: decide which notes to open (by reference, or by title when the face cites none) and what to ask each | imported only by tests |
| `shared/numbers.py` | Deterministic `parse_amount` (the comma-bug fix) | used by the FOG, the facts projection and answer scoring; the extraction prompt still asks the model for numbers (with the Indian digit-grouping rule, §9.9) |

The extraction engine still rebuilds its note map and face pages in memory per
request (§9.6); it does not read the `note_index`/`statement_index` artifacts.

**Schema state.** The v4.3 per-statement files
(`field-extraction-schema.v4_3-{pl,assets,liabilities,equity,cashflow}.json`)
are the note-driven design's target shape. They carry no `extraction_prompt` and
no unit `retrieval_query`, so **`parse_field_specs` cannot consume them**.
`modules/documents/domain/schema.py::validate_composition` is the
machine-checked gate on them (`derivation.inputs == child concept tags`, one
formula per concept, no duplicate tags). The merged
`field-extraction-schema.v4_3.json` is what `fdi-schemas import-standard` (also
run at API start) imports as the read-only system schema of the `/api/v1`
Extraction runs, and the source of the 578 Concepts of the facts layer.

**Known open issues:**

* `Settings.milvus_uri` defaults to `None`; `.env.example` sets
  `FDI_MILVUS_URI=http://milvus:19530`, and compose passes it through. If it
  is unset, `index` returns `{skipped: "vector_store not configured"}` and
  extraction retrieval finds nothing. Set `FDI_EXTRACTION_SCHEMA_PATH` if you
  want a non-default seed.
* The structure graph has no agent reader: `document_structure`, called 0 times in the
  5 recorded runs (2026-12-05), was retired in #64. The graph routes still read it.
* Duplicate taxonomy tag `WCL` (working-capital loans at sr 1.2, Buyers Credit at
  sr 1.3) — whichever loads second is unreachable. Needs a taxonomy decision.
* `RIL` has no note column on its P&L face at all, so note-following cannot
  degrade gracefully there — it must fall back to face-only + section search.
  This is *absent ≠ missed*, and the strongest argument that note-following is
  an accelerator, never a prerequisite.

---

## 13. Measured numbers (for calibration)

| What | Number | Source |
|---|---|---|
| Answer-in-context recall, dense only | 138/196 = 70.4% | RT-9 A/B, real Milvus |
| Answer-in-context recall, hybrid | 179/196 = **91.3%** | same |
| Rendered-context recall (TR-1) | 173/188 = 92.0% | LLM-free render proof |
| Field accuracy after the L1 card-label fix | 156 → **173/188** | L1 measurement |
| Generalization | TCS 187/190, RIL 186/190 | basis-fallback run |
| TCS P&L via the ported note-driven core | recall 66.0% (31/47), precision 93.9% (31/33), 9 LLM calls | design §7.2 |
| Notes resolved | TCS 9/11, RITES 8/10, RIL 0 (no note column) | design §7.1 |
| Embedding time, row fragments → cards | ~18 min → 210 s | TR-1 verification |

---

## 14. Fast index — where to look

| Concern | File |
|---|---|
| Stage contract | [`modules/documents/pipeline/stage.py`](../../backend/src/fdi/modules/documents/pipeline/stage.py) |
| Caching, hashing, persistence, billing | [`modules/documents/pipeline/run.py`](../../backend/src/fdi/modules/documents/pipeline/run.py) |
| DAG topology / staleness | [`modules/documents/pipeline/resolver.py`](../../backend/src/fdi/modules/documents/pipeline/resolver.py) |
| Stage registration (all modules) | [`workers/composition.py`](../../backend/src/fdi/workers/composition.py) |
| Celery task rules, fact-projection trigger | [`workers/tasks.py`](../../backend/src/fdi/workers/tasks.py) |
| Intake | [`modules/documents/services/intake.py`](../../backend/src/fdi/modules/documents/services/intake.py), [`modules/companies/routers/companies.py`](../../backend/src/fdi/modules/companies/routers/companies.py) (upload into a Company) |
| Stage bodies | [`modules/documents/stages/`](../../backend/src/fdi/modules/documents/stages/), [`modules/retrieval/stages/`](../../backend/src/fdi/modules/retrieval/stages/), [`modules/facts/stages/`](../../backend/src/fdi/modules/facts/stages/), [`modules/companies/stages/`](../../backend/src/fdi/modules/companies/stages/) |
| Chunking / RRF fusion | [`modules/retrieval/domain/chunks.py`](../../backend/src/fdi/modules/retrieval/domain/chunks.py) |
| Search channels | [`modules/retrieval/services/search.py`](../../backend/src/fdi/modules/retrieval/services/search.py) |
| Retrieval service (paths, scope, Evidence) | [`modules/retrieval/services/unified.py`](../../backend/src/fdi/modules/retrieval/services/unified.py) |
| Milvus adapter | [`modules/retrieval/infrastructure/milvus.py`](../../backend/src/fdi/modules/retrieval/infrastructure/milvus.py) |
| Structure graph (Postgres) | [`modules/retrieval/infrastructure/postgres_graph.py`](../../backend/src/fdi/modules/retrieval/infrastructure/postgres_graph.py) |
| Basis regions | [`modules/documents/domain/basis.py`](../../backend/src/fdi/modules/documents/domain/basis.py) |
| Note index | [`modules/facts/domain/fog/notes.py`](../../backend/src/fdi/modules/facts/domain/fog/notes.py) |
| Face detection / parsing | [`modules/facts/domain/fog/statements.py`](../../backend/src/fdi/modules/facts/domain/fog/statements.py) |
| Number parsing | [`shared/numbers.py`](../../backend/src/fdi/shared/numbers.py) |
| Table grid / markdown | [`modules/documents/domain/table_grid.py`](../../backend/src/fdi/modules/documents/domain/table_grid.py), [`modules/documents/domain/table_render.py`](../../backend/src/fdi/modules/documents/domain/table_render.py) |
| Prompts, rerank, assemble | [`modules/extraction/domain/extractor.py`](../../backend/src/fdi/modules/extraction/domain/extractor.py) |
| Extraction orchestration | [`modules/extraction/services/extractor/`](../../backend/src/fdi/modules/extraction/services/extractor/) (`orchestrator.py`, `batching.py`, `prompting.py`) |
| Schema validation | [`modules/documents/domain/schema.py`](../../backend/src/fdi/modules/documents/domain/schema.py) |
| Validation, calibration, coverage | [`modules/facts/domain/`](../../backend/src/fdi/modules/facts/domain/) (`validation.py`, `confidence.py`, `coverage.py`) |
| FOG build / mapping / reasoning | [`modules/facts/domain/fog/`](../../backend/src/fdi/modules/facts/domain/fog/) |
| HTTP surface (route order) | [`api/router.py`](../../backend/src/fdi/api/router.py); each module's `router.py` or `routers/` |
| Layering rules | [`backend/.importlinter`](../../backend/.importlinter), [modular-monolith.md](modular-monolith.md) |

**Related design docs:**
[note-driven extraction](../superpowers/specs/2026-08-01-note-driven-extraction-design.md) ·
[table representation (TR-1)](../superpowers/specs/2026-07-22-table-representation-design.md) ·
[ingestion audit](2026-07-19-ingestion-audit-and-improvement-plan.md) ·
[retrieval roadmap](retrieval-roadmap.md)
