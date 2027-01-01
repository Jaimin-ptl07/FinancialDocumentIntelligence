# 01 · System Overview — How FDI Works

> Part of the FDI technical documentation set ([index](README.md)). This document is the
> narrative map: what the system is, how a Report flows through it, and why it is built
> the way it is. Regenerated 2026-12-12 from `main` (94a1104); frontend sections updated for the redesign at 046cec4. Domain terms (Company,
> Report, Observation, Financial fact, Claim, Evidence, ...) are defined in
> [`CONTEXT.md`](../../CONTEXT.md); this document uses them in that sense.

---

## 1. What this project is

**Financial Document Intelligence (FDI)** turns the annual-report PDFs of Indian listed
companies into structured, provenance-linked financial data, and answers questions about
them with cited, verified figures.

An Invitee (there is no self-signup; an admin creates accounts with `fdi-admin`) creates
a **Company** and uploads its annual reports. Each upload is a **Report** for one Fiscal
year. FDI then:

- OCRs it with Azure Document Intelligence and rebuilds its structure (headers/footers,
  cross-page tables, sections, notes);
- classifies sections with Azure OpenAI, stores a structure graph in Postgres, and
  indexes chunks for hybrid search (local BGE-small embeddings + BM25 in Milvus);
- builds a deterministic **Financial Object Graph (FOG)** of every statement and note row,
  maps rows onto FDI's standard taxonomy (578 Concepts), and projects the result into
  **Financial facts** in Postgres;
- offers four things on top: an evidence-first **research assistant** (a LangGraph
  supervisor with specialist agents), **Extraction schemas and runs** with CSV/XLSX export,
  an append-only **Audit log**, and an admin-only **Prompts & models** registry backed by
  self-hosted Langfuse tracing (LLMOps).

The defining property is **auditability**: every number traces back to a page and a
bounding polygon in the source PDF, every computed number carries its formula and inputs
(computed by code, never by the model), and an answer may only state figures that were
verified against Evidence and Financial facts.

The corpus in use today is a handful of real filings (TCS, RIL, RITES/REMC) on a single
Windows machine under Docker Compose. A production compose file (`docker/compose.prod.yml`)
exists for the Gated demo deployment. Every expensive step is cached so nothing is paid
for twice.

## 2. The machines

FDI is one backend codebase (`backend/src/fdi`, a modular monolith of 13 modules —
see [03-backend.md](03-backend.md) and `docs/architecture/modular-monolith.md`) that runs
as several processes: the FastAPI `api`, a Celery `worker` on queue `celery` (stages and
jobs), an `agent-worker` on queue `fdi.agent` (Agent runs), and an `outbox-relay`
(`fdi-agent relay`). Four flows run through them:

```
  PDF ──POST /api/v1/companies/{id}/reports──▶ intake (checksum, doc_key, version) ──▶ dispatch "ocr"
                                                                                          │
  ╔══════════ INGESTION DAG (Celery fdi.run_step,  25 stages incl. test stage `ping`) ═════▼═══════╗
  ║ d0 ocr (Azure DI)                                                                             ║
  ║ d1 normalize · structure (chrome, cross-page tables) · linking (figures/captions/footnotes)  ║
  ║ d2 ast                                                                                        ║
  ║ d3 graph · ontology · semantic (Azure OpenAI section classification)                          ║
  ║ d4 provenance (page+bbox) · quality · graph_load (Postgres graph_node/graph_edge)             ║
  ║ d5 basis (standalone/consolidated) · issuer (CIN) · knowledge                                 ║
  ║ d6 chunks (sections + table cards) · statement_index · note_index                             ║
  ║ d7 embedding (BGE-small, local) · fog_objects (deterministic FOG)                             ║
  ║ d8 index (Milvus dense + BM25) · fog_mapping (memory → lexical → Azure OpenAI)                ║
  ║ d9 fog_reason (compose · validate · calibrate)                                                ║
  ║ effects: company_link (after issuer) · facts (after fog_reason AND company_link)              ║
  ╚═══════════════╤═══════════════════════════════════════════════╤══════════════════════════════╝
                  │ company_link: file Report under its Company   │ facts: store its figures
                  ▼                                               ▼
        Company registry (CIN, ADR-0003/0020)       FACTS PROJECTION → Observations, Financial facts
                                                    (Postgres; rebuildable, ADR-0006)
                  │                                               │
                  └──────────────┬────────────────────────────────┘
                                 ▼
  ┌────────────────── READ / ACT SIDE ─────────────────────────────────────────────────────────┐
  │ RESEARCH  Conversations, Research sessions, /ask → Agent run (fdi.run_agent, LangGraph)    │
  │           supervisor → specialists → tools (RetrievalService, FinancialFactService, ...)   │
  │           → verify Claims → answer from verified Claims only → SSE to the browser          │
  │ EXTRACTION  Extraction schema version × Reports → Extraction run (fdi.run_job)             │
  │           → Extracted values → review → CSV/XLSX export                                    │
  │ FINANCIALS  /api/v1/companies/{id}/financial-facts, /financial-history, metrics            │
  └────────────────────────────────────────────────────────────────────────────────────────────┘
  Cross-cutting: Audit log (same-transaction audit_event rows) · usage ledger + Daily spend cap ·
  LLMOps (prompt/model registry, OTel → Sentry and → self-hosted Langfuse)
```

### 2.1 Ingestion DAG

A content-addressed, cached Celery DAG. Each stage declares `name`, `version` and `deps`
and registers itself in the stage `REGISTRY` (`backend/src/fdi/modules/documents/pipeline/`).
When a stage finishes, the worker dispatches its ready successors as further
`fdi.run_step` tasks. Every artifact is stored in MinIO at
`artifacts/{doc_id}/{stage}/v{version}/{input_hash}.json`
(`modules/documents/domain/keys.py`), where the input hash folds in the upstream output
hashes. Re-running a stage on the same input is a cache hit; bumping a stage's `version`
regenerates it and everything downstream without re-paying for OCR. The full dependency
table is the committed snapshot `backend/tests/unit/architecture/snapshots/stages.json`.

Stages live in the module whose domain they compute: `ocr` … `knowledge` in
`modules/documents/stages/`, `issuer` and `company_link` in `modules/companies/stages/`, the FOG
stages, `facts` and the statement/note indexes in `modules/facts/stages/`, and chunks/embedding/index/graph_load
in `modules/retrieval/stages/`.

The stages that call a paid service are `ocr` (Azure DI), `semantic` and `fog_mapping`
(Azure OpenAI). `fog_mapping` tries mapping memory and lexical matching first and sends
only the residue to the model. `embedding` runs BGE-small locally on CPU.

### 2.2 Facts projection

Two steps write to Postgres instead of making an artifact
(`backend/src/fdi/modules/documents/pipeline/effects.py`):

- `company_link`, after `issuer`, files the Report under its Company by CIN (or leaves it
  *Awaiting confirmation*);
- `facts`, after `fog_reason` and `company_link`, writes the Report's Observations and
  recomputes the affected Financial facts (`project_document`).

They fail, and are tried again, like every other step. A correction by an Invitee asks for
`facts` again.

Facts are a rebuildable projection of artifacts (ADR-0006): the `facts` step
and `fdi-facts project|backfill|rebuild --yes` regenerate them. Selection is by fixed
rule: a correction beats everything; otherwise the latest Report wins, preferring
statement face > note > accepted Extracted value > composed subtotal. Restatements and
"sources differ" disagreements are kept beside the fact. 13 Metrics (operating margin,
revenue growth, debt to equity, ...) are computed in code by
`modules/facts/domain/calculation.py` (ADR-0007), never by the model.

### 2.3 Research agent

A question in the Research chat (`POST /api/v1/conversations/{id}/messages`), a Research
session follow-up, or legacy `POST /ask` becomes an **Agent run**. Admission goes through
`modules/jobs/submission.py::submit_job` (rate limit, quota). The run row and an outbox row
are written in one transaction and published as `fdi.run_agent` on queue `fdi.agent`
(transactional outbox, ADR-0010). The agent worker runs a LangGraph graph inside the
Celery task (ADR-0008), checkpointed to Postgres schema `langgraph` (ADR-0009) so a
killed run resumes at its last step.

The `supervisor` graph (`modules/research/supervisor/graph.py`) runs
`context → understand → scope → plan → research → verify → synthesize → record [→ report]`:

- `understand`/`scope` classify the request and resolve Companies; a misspelled Company
  gets a "Did you mean …?" clarification, an unknown one a "No Reports for this company"
  refusal.
- `plan` hands Agent tasks to specialists (research, extraction, analytics, comparison,
  reporting; verification runs in `verify`). Each specialist calls only its allowed tools
  from one registry (`modules/research/tools/specialists.py::agent_registry`): company
  resolution, hybrid search, page/table/note inspection, concept and metric discovery,
  Financial fact lookup and Metric calculation, cross-report comparison, extraction
  tools (an Extraction run above 20 cells asks the Invitee for **Approval**), and
  Research session/report tools.
- `verify` checks every Claim. Figures are checked deterministically against the cited
  Evidence, the Financial facts and recomputed Metrics; qualitative Claims are judged by
  a model on the cited text only. Text addressed to an AI is never support, and a
  headline figure that contradicts a Financial fact is not verified (#182). Failed key figures get one more research round.
- `synthesize` writes the answer from verified Claims only; the answer policy
  (`modules/agents/domain/answer_policy.py`, ADR-0012) rejects any unverified figure.
  When nothing verifies, the answer states the gaps the fact tools reported
  (`no_report`, `not_processed`, `missed`, `not_reported`, `not_found`) and which fiscal years and bases
  FDI holds.

Run events are `agent_event` rows written with a Postgres `NOTIFY`; the API streams them
over SSE (`/api/v1/conversations/{id}/events`, `/api/v1/agent-runs/{id}/events`). The chat
streams only the policy-passed answer (ADR-0019). Two other graphs share the runtime:
`ask` (the older single-agent tool loop behind `/ask`) and `research_report`. The full
step-by-step trace with file paths is §6 of `docs/architecture/modular-monolith.md`.

Retrieval for all of this is `RetrievalService` (`modules/retrieval/services/unified.py`):
dense and BM25 fused by RRF, with structured / hybrid / structural / cross-document paths
that each degrade independently. It returns Evidence whose identity is its location in
the Report, not how it was found (ADR-0005).

### 2.4 Extraction

FDI ships one read-only **system schema** (the standard v4.3 schema,
`docs/architecture/field-extraction-schema.v4_3.json`, imported by
`fdi-schemas import-standard` and at API start). Invitees create their own schemas or
fork a published version; published versions are immutable, each schema has at most one
draft, and publishing carries a change note (ADR-0004, ADR-0022). An **Extraction run**
reads one schema version over a set of Reports and pays only for Field × Report pairs
that are missing or stale; a draft run is a dry run whose values never stand as FDI's
values (ADR-0023). Extracted values can be accepted, corrected or rejected, and a run's
results exported as CSV or XLSX. The older routes `POST /extract/document` and
`POST /factsheet/document` were retired in #62 (2026-12-29).

### 2.5 Cross-cutting: audit, usage, LLMOps, evaluation

- **Audit log** — `audit_event` rows, append-only, written in the same transaction as the
  change they record (ADR-0018). An Invitee sees their own; an admin sees everyone's.
  Agent runs are linked from audit events, not copied into them.
- **Usage** — every model call is priced at its Model config and recorded in a ledger;
  the Daily spend cap (INR, per Invitee per UTC day) is checked when work is submitted
  and enforced inside runs.
- **LLMOps** — OpenTelemetry spans go to Sentry (content-free, ADR-0015) and, filtered to
  model behaviour, to a self-hosted Langfuse v4 stack in its own compose project
  `fdi-obs` (ADR-0024). Prompt versions and Model configs for 14 operations are versioned
  in Postgres; a Draft becomes Live only after an eval shows no per-kind drop and no item
  regression and an admin approves it (ADR-0025). Admin UI at `/prompts`; operator guide
  `docs/operations/llm-observability.md`.
- **Evaluation** — `scripts/score_pipeline.py` scores extraction/FOG/facts against the
  hand-keyed ground truth in `docs/groundtruth/`; `scripts/eval_answers.py` runs the
  96-item `/ask` benchmark (`docs/groundtruth/benchmark/v0/`, with a recorded baseline);
  `scripts/eval_user_scenarios.py` runs the Layer 7 user simulation (30 scenarios,
  `docs/groundtruth/benchmark/user-simulation/v1/`). These measure; they are release
  checks, not CI gates (ADR-0015). The optional LLM judge never gates or blends into
  scores.

## 3. Lifecycle of one Report

1. **Upload into a Company** (`POST /api/v1/companies/{company_id}/reports`, multipart).
   Intake stores the PDF content-addressed by sha256, dedups on checksum, and gives the
   upload a `doc_id` (UUID) under a `doc_key` + `version` business identity. The route
   dispatches `ocr` immediately. (The legacy `POST /documents` does **not** dispatch;
   an admin calls `POST /documents/{doc_id}/ocr` after it.)
2. **OCR** — Azure Document Intelligence `prebuilt-layout` (API `2024-11-30`). The
   artifact keeps a stable subset: pages, paragraphs with roles/spans/bounding regions,
   tables with cells, sections, figures.
3. **Structure** — removes header/footer chrome, stitches cross-page tables (with a
   column-header guard), canonicalizes grids (spanning cells expanded, nested headers
   joined). `linking` ties figures, captions and footnotes.
4. **Normalize → AST** — a vendor-neutral block list, then a section tree. The `s{i}`
   section identity is born here and reused by the graph (`graph_node` ids are
   `{doc_id}:{bare_id}`), the chunks and the Milvus index.
5. **Graph, semantics, provenance** — `graph` (CONTAINS / READING_ORDER edges, loaded
   into Postgres by `graph_load`, ADR-0026), `semantic` (one model call per section,
   individually guarded), `provenance` (every node → page + polygon by index lookup,
   never text matching), `quality`, `ontology`, `knowledge`.
6. **Basis and issuer** — `basis` finds Standalone vs Consolidated page regions (Indian
   filers print two near-duplicate statement sets); `issuer` reads the CIN. The worker
   files the Report under its Company. If the CIN contradicts the Company it was uploaded
   into, or cannot be read, or the Company already has another Report for that Fiscal
   year (#183), the Report is *Awaiting confirmation* until an Invitee
   confirms (ADR-0020).
7. **Retrieval substrate** — `chunks` (section chunks + table cards), `embedding`
   (BGE-small, 384-dim), `index` (Milvus collection `fdi_chunks_v3` by default, dense +
   BM25, with basis/kind metadata).
8. **FOG** — `statement_index` (statement faces found by content), `note_index` (the
   report's own note navigation), `fog_objects` (LineItems with provenance, typed edges,
   footing checks), `fog_mapping` (row label → Concept), `fog_reason` (composition,
   validation, calibration).
9. **Facts** — the worker projects Observations and Financial facts once both `issuer`
   and `fog_reason` are done.
10. **Use** — the Report now appears under its Company (Filings, Financials), is
    searchable by the research agent, and can be read by Extraction runs. Stage progress
    is at `GET /documents/{doc_id}/stages`.

## 4. Project history & status

Built as a sequence of spec → plan → TDD sub-projects (`docs/superpowers/specs/`,
`docs/superpowers/plans/`). 871 commits on `main`, 2026-07-15 → 2026-12-11.

| When | Family | Scope |
|---|---|---|
| 2026-07 → 08 | **SP-1…SP-18** | Ingestion layer: stage/DAG framework, eval harness, intake, OCR, normalization, structural intelligence, AST, graph, semantic, ontology, provenance, embeddings, indexes, knowledge, quality, first UI |
| 2026-07 → 08 | **RT-1…RT-9** | Retrieval layer: chunks, vector, BM25, hybrid RRF, graph/structured/entity retrieval, first `/ask` agent |
| 2026-07 → 08 | **EX, audit program, FOG** | Schema-driven extraction, costing, cell-precise regions; v4 taxonomy, derivation/validation/coverage/XBRL (PR #1, 2026-07-29); Financial Object Graph phases 0–7 |
| 2026-11-22 | **Productionization + S1** | FOG and productionization merged to `main`; S1 eval suite (fact lookup, citation validity, latency/cost, research items, optional LLM judge) and the `/ask` baseline |
| 2026-11-22 → 24 | **S2** | Company registry by CIN, Fiscal years and bases, link confirmation, Workspaces, one Report per Fiscal year, RIL basis anchors (#57) |
| 2026-11-28 | **S3–S6** | Dynamic Extraction schemas & runs (#63), unified retrieval / Evidence (#65), Financial facts projection (#69), LangGraph agent runtime with checkpointer and outbox (#71) |
| 2026-11-29 | **S7–S10** | Supervisor + verification (#72), specialist agents, Research sessions & reports (#79), company-centric frontend with fetch-SSE (#80), hardening: OTel → Sentry, failure matrix, load test (#81) |
| 2026-11-29 → 30 | **UX epic #90** | Four-section navigation and design system v2 (#92), audit events + Audit log screen (#91, #96), Companies & Filings (#94), Research chat (#93), inline agent activity (#99), one schema builder (#100), Extraction runs + XLSX (#101) |
| 2026-12-02 | **LLMOps phase 1 (#107)** | Model-call metadata, generation spans, Langfuse sink, run-quality scores, trace roots (#109, #112–#115); company-acronym resolution fix (#111) |
| 2026-12-03 | **LLMOps phase 2 (#124)** | Prompt/model registry: core, pinning, pricing, eval gate, admin API, `/prompts` screen, docs (#125–#131) |
| 2026-12-06 | **Stack trim, graph → Postgres** | Stack trim (#134); Neo4j removed, structure graph in Postgres (#135, ADR-0026) |
| 2026-12-10 | **Modular monolith** | Backend reorganised into `fdi/modules/<module>/` with import-linter contracts (#141–#148, ADR-0027), with no behaviour change (route/OpenAPI/ORM/stage snapshots frozen) |
| 2026-12-11 | **Layer 7 + fixes** | User-simulation eval (#152); concept discovery (#153), company typo tolerance (#154), Alembic drift check in CI (#155), gap-aware answers (#156), metric discovery (#157), lazy Celery config / agent-ops test flakes (#158) |
| 2026-12-12 | **Frontend redesign** | "Quiet precision" design system and grouped navigation (ADR-0028): token-based primitives, app shell with command palette and shortcuts, redesigned Companies, Company, Research, Schemas & Extraction, Audit log, Prompts & models and sign-in screens, axe pass (#159); financial-history query parameters fixed (#160) |

Current state (2026-12-12): Alembic head `0039_structure_graph`; 159 HTTP operations
(112 under `/api/v1`); 23 registered stages; 4 Celery tasks; 9 console scripts; 28 ADRs.

Historical measurements (recorded in `docs/architecture/pipeline-end-to-end.md` §13 and
the FOG phase plans; not re-measured for this document): hybrid retrieval recall 91.3%
vs 70.4% dense-only; extraction accuracy 173/188 after the table-card label-column fix;
generalization TCS 187/190, RIL 186/190. The S1 `/ask` baseline lives in
`docs/groundtruth/benchmark/v0/baseline/`.

## 5. Design philosophy — the invariants

Each of these is enforced by a test, a lint contract or code review. Cheap now, expensive
to retrofit.

1. **Domain code is pure.** Every `fdi.modules.*.domain` package and `fdi.shared` does no
   I/O and reads no config, clock or RNG; they may not import sqlalchemy, fastapi,
   celery, openai, langgraph, pymilvus, `fdi.infrastructure`, `fdi.core.config`, ...
   (`fdi-domain-purity` in `backend/.importlinter`).
2. **Modules depend downward, through public APIs only.** identity → audit → llmops →
   usage → jobs → documents → companies → facts → retrieval → extraction → agents →
   research → evaluation. Cross-module access goes through `fdi.modules.<m>` (its lazy
   `__init__`) or `.domain`; a repository may read another module's models for joins,
   never write them. 33 import-linter contracts enforce this (ADR-0027).
3. **Determinism.** A stage re-run on the same input yields a byte-identical artifact:
   `canonical_json` (`fdi/shared/serialization.py`: sorted keys, fixed separators), stable
   sorts, no clock/RNG in artifact bodies. `test_stage_core_digest.py` pins the FOG
   stages' code so a change forces a version decision.
4. **Artifacts are content-addressed and version-stamped.** `v{N}` in the key is the
   backfill mechanism; schema-dependent stages fold `key_material` into the key too.
5. **Provenance survives every transform.** Every derived object traces to page,
   polygon and span. Evidence identity is location-based (ADR-0005).
6. **Code computes, the model labels.** Amounts are parsed by
   `fdi/shared/numbers.py::parse_amount` (lakh/crore grouping, parenthetical negatives);
   Metrics come from a closed catalogue in `modules/facts/domain/calculation.py`
   (ADR-0007). Unknown concept or metric names are tool errors with `did_you_mean`
   suggestions, never silent gaps.
7. **Only verified Claims reach an answer** (ADR-0012, ADR-0019). Unverified Claims are
   listed apart with why.
8. **Facts are a projection.** Financial facts can be dropped and rebuilt from artifacts
   (ADR-0006).
9. **Audit in the same transaction.** An audit event commits or rolls back with the change
   it records (ADR-0018).
10. **Prefork only, no loop at import.** Workers run `--pool=prefork`, `acks_late`,
    prefetch 1; concurrency comes only from `FDI_WORKER_CONCURRENCY` /
    `FDI_AGENT_WORKER_CONCURRENCY`, never a `--concurrency` flag. No event loop, engine
    or pool is created at import; `asyncio.run()` once per task, never `async def` under
    `@app.task`; workers read Settings lazily on first config read (#158).
11. **Degrade, don't fail.** In pipeline and retrieval code each I/O step is individually
    guarded: one section's failed model call degrades that section; one retrieval path
    failing is reported as degraded while the others still answer; a failed Company
    filing or fact projection is logged, never fails the stage.
12. **Config from the environment.** `fdi/core/config.py::Settings` reads `FDI_*` env vars
    and rejects unknown ones (retired `FDI_NEO4J_*` are tolerated). By design, the Live
    Model config per operation lives in the registry; `FDI_GPT_*` only seed new
    operations and serve an outage.
13. **Measured, not reputed.** Algorithm choices are decided by the eval harness and
    hand-keyed ground truth (`docs/groundtruth/`); roadmap docs record before/after.

## 6. What runs where (one-glance summary)

Paths are relative to `backend/src/fdi/` unless they start at the repo root.

| Concern | Technology | Where |
|---|---|---|
| API | FastAPI + uvicorn (no Swagger/ReDoc/`openapi.json` served) | `main.py`, `lifespan.py`, `api/router.py`, each module's `router.py`/`routers/` |
| Async work | Celery prefork over RabbitMQ, Redis result backend; queues `celery` and `fdi.agent` | `workers/app.py`, `workers/tasks.py`, `workers/composition.py` |
| Agent runtime | LangGraph, Postgres checkpointer (psycopg, schema `langgraph`) | `modules/agents/runtime/`, `modules/research/supervisor/` |
| Relational data | PostgreSQL 18.4 (async SQLAlchemy 2 + asyncpg, Alembic) | `infrastructure/db/`, each module's `models.py`, `backend/alembic/` |
| Structure graph | Postgres tables `graph_node` / `graph_edge` | `modules/retrieval/infrastructure/postgres_graph.py` |
| Artifacts | MinIO (S3 API) | `infrastructure/storage/artifact_store.py` |
| Vector + BM25 | Milvus 2.6 (+ etcd) | `modules/retrieval/infrastructure/milvus.py` |
| OCR | Azure Document Intelligence `prebuilt-layout` | `infrastructure/ocr/azure.py` |
| LLM | Azure OpenAI, one call policy (retry, backoff, budget) | `infrastructure/llm/model_policy.py`, `modules/agents/infrastructure/azure_agent.py`, `modules/extraction/infrastructure/azure_extractor.py` |
| Embeddings | local BGE-small via fastembed (ONNX, CPU, 384-dim) | `infrastructure/embeddings/bge.py` |
| Observability | structlog, OpenTelemetry → Sentry and → Langfuse | `observability/`; Langfuse stack in repo-root `observability/compose.yml` |
| Frontend | Next.js 16 App Router + TS + TanStack Query + Tailwind 4 | `frontend/` |

Full detail: [02-tech-stack.md](02-tech-stack.md).

## 7. Where to read next

- **[02-tech-stack.md](02-tech-stack.md)** — every tool, library, version, and why it is there
- **[03-backend.md](03-backend.md)** — modules, stage framework, stage catalog, agents, facts
- **[04-data-stores.md](04-data-stores.md)** — Postgres/MinIO/Milvus schemas, artifact shapes
- **[05-api.md](05-api.md)** — HTTP endpoints
- **[06-frontend.md](06-frontend.md)** — routes, app shell, components, design system
- **[07-setup-and-operations.md](07-setup-and-operations.md)** — setup, env, compose, tests, gates

Project docs kept current by the project's own process:

- [`CONTEXT.md`](../../CONTEXT.md) — the domain glossary
- `docs/adr/` — 27 architecture decision records (0001–0027)
- `docs/architecture/modular-monolith.md` — module map, import rules, the agentic research
  trace, how to add a module/route/stage/CLI
- `docs/architecture/modular-monolith-path-map.md` — where each pre-restructure file went
  (translates old `fdi.core` / `fdi.pipeline` / `fdi.platform` paths)
- `docs/architecture/2026-11-21-agent-system-design.md` — the agent system design (S1–S10)
- `docs/operations/` — deploy-day runbook, laptop stack, LLM observability, release
  checklist, failure matrix
- `docs/architecture/ingestion-roadmap.md`, `docs/architecture/pipeline-end-to-end.md`,
  `docs/architecture/retrieval-roadmap.md` — ingestion and retrieval history (written
  before the restructure; the module paths in them are the old ones)
