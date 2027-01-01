# 03 · Backend Reference: modules, pipeline, agents

> Part of the FDI technical documentation set ([index](README.md)). Python 3.13, FastAPI,
> Celery (prefork), SQLAlchemy 2 async on Postgres, MinIO, Milvus, LangGraph, Azure
> Document Intelligence and Azure OpenAI, local BGE-small embeddings. Regenerated
> 2026-12-12 against `main`. Paths are repo-relative; `M/` means
> `backend/src/fdi/modules/`.
>
> The authoritative structure guide is
> [docs/architecture/modular-monolith.md](../architecture/modular-monolith.md) (module
> table, import rules, the agentic research trace step by step, and how to add a module,
> route, stage, CLI, job kind or tool). This page summarises it and covers the runtime
> behaviour of each part. Where each pre-restructure file went:
> [modular-monolith-path-map.md](../architecture/modular-monolith-path-map.md).

---

## 1. Layout and rules

### 1.1 The tree

```
backend/src/fdi/
├── main.py          create_app(), `app` (uvicorn fdi.main:app)
├── lifespan.py      the API's composition root (engine, clients, registries)
├── cli/             console-script roots (thin; most call M/<m>/cli.py)
├── api/             router.py (include_routers, v1_router), routers/ (health,
│                    job_results, analytics), errors.py, middleware.py, openapi.py
├── workers/         app.py (Celery app), composition.py (registries), tasks.py (4 tasks)
├── modules/         the 13 business modules
├── infrastructure/  db/, storage/ (MinIO), broker/, llm/ (model_policy), ocr/ (Azure DI),
│                    embeddings/ (BGE)
├── observability/   tracing (OTel), sentry, langfuse, correlation
├── core/            config.py (Settings), logging.py, security.py
└── shared/          pure kernel: hashing, serialization, numbers, quantity,
                     reporting_unit, llm/ (call, pricing, usage)
```

`fdi/core` is app plumbing, not domain logic. Pure domain code lives in each module's
`domain/`.

Every module has the same skeleton (a file that does not apply is omitted; a file
past ~800 lines becomes a package of the same name): `__init__.py` (the public API, a
lazy PEP 562 `_EXPORTS` table), `domain/`, `ports.py`, `service.py`/`services/`,
`repository.py`/`repositories/`, `models.py`, `schemas.py`, `presenters.py`,
`dependencies.py`, `router.py`/`routers/`, `cli.py`, `stages/`, `infrastructure/`.

### 1.2 Import rules

All contracts are in [`backend/.importlinter`](../../backend/.importlinter) (33
contracts) and run in CI. Run from `backend/`, with stdout not redirected (on Windows it
exits 1 under a cp1252 redirect even when every contract is kept):

```bash
cd backend && uv run lint-imports --config .importlinter
```

| Rule | What it enforces |
|---|---|
| Entrypoint layers | `cli` > `main : lifespan` > `api \| workers` > `modules` > `infrastructure` > `observability` > `core \| shared`. `api` and `workers` may not import each other; `exhaustive = true`, so a new top-level package fails until it gets a layer. The single exemption: `fdi.lifespan -> fdi.workers.tasks`. |
| Layers inside a module | routers/cli > dependencies, presenters > graphs > supervisor > services, pipeline, stages, runtime, tools > repositories, infrastructure > ports, models, schemas > domain. |
| Domain purity | `fdi.modules.*.domain` and `fdi.shared` import no SQLAlchemy, FastAPI, Celery, httpx, Redis, OpenAI, LangGraph, pymilvus, OTel, Sentry, asyncpg, `fdi.infrastructure`, `fdi.observability` or `fdi.core.config`. Domain functions are pure, deterministic and total. |
| Module order | Lowest first: identity → audit → llmops → usage → jobs → documents → companies → facts → retrieval → extraction → agents → research → evaluation. A module imports only modules below it. |
| Public API only | From outside, a module is reached through `fdi.modules.<m>` and `fdi.modules.<m>.domain`. Exception ("Option 1"): a module's repository may import another module's `models` for read-only joins. |
| Writes go through the owner (R10.1) | A write to another module's table goes through that module's public repository or service. |
| No driver in the application tier | Only adapters (`infrastructure/db/listener.py`, a module's `infrastructure/`) import `asyncpg`. |

A lower module never calls a higher one; the higher one registers itself at the
composition root ([`workers/composition.py`](../../backend/src/fdi/workers/composition.py),
imported by the worker, the relay and the API): the stage `REGISTRY` (documents), job
handlers (jobs), outbox stale sweepers (jobs), Report erase hooks (companies), the
prompt catalogue `ALL_PROMPTS`, and eval candidates (evaluation).

Structure is also pinned by tests under `backend/tests/unit/architecture/`:
`test_behaviour_freeze.py` (snapshots of routes, full OpenAPI, ORM metadata, stages,
Celery task names and console scripts in `snapshots/`; regenerate deliberately with
`FDI_FREEZE_UPDATE=1 uv run pytest tests/unit/architecture -q`),
`test_fresh_import_cycles.py` and `test_public_routes.py`.

## 2. The 13 modules

Lowest first. Tables are the module's own ORM tables (`M/<m>/models.py`).

| Module | Owns | Key code | Tables |
|---|---|---|---|
| **identity** | Users ("Invitees"), login, JWT access + rotating refresh tokens, the access-token gate, the admin flag, `fdi-admin` | `identity/router.py`, `identity/dependencies.py` (`require_access_token`, `CurrentUserDep`, `AdminUserDep`), `identity/cli.py` | `app_user`, `refresh_token` |
| **audit** | Append-only audit log written in the same transaction as the change (ADR-0018); `@audited` route decorator; `fdi-audit backfill` | `audit/domain/events.py`, `audit/dependencies.py`, `audit/repositories/` | `audit_event` |
| **llmops** | Prompt and model registry: drafts, eval gate, admin approval, rollback, promotion between environments; run quality | `llmops/services/{resolver,gate,promotion,seed,rules}.py`, `llmops/domain/{gate,model_config,model_prices,run_quality}.py` | `llm_prompt_version`, `llm_model_config`, `llm_eval_run` |
| **usage** | OCR and LLM usage ledger, INR pricing, per-user daily spend cap, daily quota counters | `usage/service.py`, `usage/repository.py` | `ocr_usage_event`, `llm_usage_event`, `daily_quota` |
| **jobs** | API jobs, admission (`submit_job`), per-user limits, transactional outbox, leases, the facts task's sender | `jobs/{submission,limits,outbox,leases,dispatch,service}.py` | `api_job`, `outbox_event` |
| **documents** | Report intake, artifact keys, the stage framework, document-level stages, costing routes | `documents/pipeline/`, `documents/services/intake.py`, `documents/domain/`, `documents/stages/` | `document`, `stage_run`, `service_health` |
| **companies** | Company registry keyed by CIN (ADR-0003), name resolution, filings, Report erase, Workspaces, the `issuer` stage | `companies/services/{registry,resolution,filings,workspaces}.py`, `companies/stages/issuer.py` | `company`, `company_identifier`, `company_change`, `report_link_change`, `workspace`, `workspace_company` |
| **facts** | Financial Object Graph (FOG) stages and rules, taxonomy and Concepts, the Financial facts projection, Metrics, comparisons | `facts/domain/fog/`, `facts/domain/{projection,financial_facts,calculation,comparison}.py`, `facts/service.py` | `concept`, `financial_projection`, `financial_observation`, `financial_fact`, `financial_validation` |
| **retrieval** | `RetrievalService` and Evidence, Milvus vector store, Postgres structure graph, chunk/embedding/index/graph-load stages | `retrieval/services/unified.py`, `retrieval/infrastructure/{milvus,postgres_graph}.py`, `retrieval/ports/` | `graph_node`, `graph_edge` |
| **extraction** | Extraction schemas (system + user, versions, drafts, forks), the extractor engine, Extraction runs, value review, export | `extraction/domain/schema/`, `extraction/services/{schemas,runs,execution}.py`, `extraction/services/extractor/` | `extraction_schema`, `extraction_schema_version`, `extraction_schema_draft`, `extraction_field`, `extraction_run`, `extraction_run_report`, `extraction_run_item`, `field_read`, `value_review` |
| **agents** | Generic agent runtime: runs, tasks, events, approvals, checkpointer, tool registry and read tools, Claims and the answer policy, prompts, Conversation storage | `agents/runtime/`, `agents/tools/`, `agents/domain/`, `agents/infrastructure/` | `agent_run`, `agent_task`, `agent_event`, `agent_approval`, `agent_tool_invocation`, `conversation`, `conversation_message` |
| **research** | The research application: supervisor graph, specialist registry, Conversations service, Research sessions and reports, `/ask`, Report filing routes (`/api/v1/reports`) | `research/supervisor/`, `research/graphs.py`, `research/tools/`, `research/services/`, `research/routers/` | `research_session`, `research_finding`, `evidence_snapshot`, `analytics_result`, `comparison_result`, `research_report`, `agent_write` |
| **evaluation** | Eval runner and candidates, datasets, scoring and judge, benchmark and user-scenario scoring, registry draft evals | `evaluation/services/{runner,eval_run}.py`, `evaluation/services/llm_eval/`, `evaluation/domain/` | `eval_run`, `eval_case_result` |

## 3. Entry points

### 3.1 FastAPI

- [`main.py`](../../backend/src/fdi/main.py) `create_app()`: Sentry init (no-op without
  `FDI_SENTRY_DSN`), OpenTelemetry instrumentation, problem+json error handlers,
  `CorrelationIdMiddleware`, then CORS outermost (`FDI_CORS_ORIGINS`, credentials on,
  RateLimit headers exposed), then `include_routers(app)`.
- `docs_url`, `redoc_url` and `openapi_url` are `None`: no Swagger, ReDoc or
  `/openapi.json`. The `/api/v1` document is generated offline with
  `python -m fdi.api.openapi` (see [05-api.md](05-api.md)).
- [`lifespan.py`](../../backend/src/fdi/lifespan.py), the composition root, puts on
  `app.state`: async engine and session factory; MinIO client and `ArtifactStore`
  (best-effort `ensure_bucket`); `BgeEmbeddingClient`, `MilvusVectorStore.from_settings`
  (may be `None` when unconfigured or down), `PostgresGraphStore`; the Azure agent and
  extractor clients; a best-effort import of the standard Extraction schema if the
  database has none; the `DagResolver`; `StepDispatcher` and `OutboxDispatcher`
  (publishing `fdi.run_agent` / `fdi.run_job`); the
  agent budget and graph catalogue (`research/graphs.py::default_graphs`); the
  `RunEventNotifier` (one Postgres `LISTEN` for SSE wake-ups); the `LlmRegistry`
  resolver (listens for registry `NOTIFY`); eval `CANDIDATES`; `RateLimits` (daily
  quotas, concurrency cap, spend cap).
- The only API-side import of worker code is the local
  `from fdi.workers.tasks import ...` inside the lifespan. Importing it also imports
  `workers/composition.py`, which registers every stage, job handler, sweeper and erase
  hook in the API process.
- Route registration order and the gate: [05-api.md](05-api.md).

### 3.2 Celery

[`workers/app.py`](../../backend/src/fdi/workers/app.py) builds one app, `fdi`.

- **Lazy configuration (#150).** Building the app reads no environment. Everything
  that needs Settings (broker, result backend, concurrency, time limits, Sentry,
  tracing) runs in `_configure`, set as `app.on_configure` and called the first time
  anything reads `app.conf`. So `import fdi.workers.tasks` works in a process without
  the `FDI_` environment. Task autodiscovery is lazy too (`force=False`), to avoid a
  fatal circular import.
- Config: prefork only (pool set on the compose command line), `worker_concurrency =
  FDI_WORKER_CONCURRENCY` (never a `--concurrency` flag; the `agent-worker` service maps
  `FDI_AGENT_WORKER_CONCURRENCY` onto it), `task_acks_late`,
  `task_reject_on_worker_lost` (not for `fdi.run_step`: Postgres is its queue), prefetch 1, `worker_max_tasks_per_child=50`, JSON only,
  UTC.
- Queues: default `celery` (stages, projections, API jobs), `fdi.azure` and `fdi.steps` for
  the stages when `FDI_SPLIT_LANES` is on (off by default), and `fdi.agent` (routed:
  `task_routes = {"fdi.run_agent": {"queue": "fdi.agent"}}`). `fdi.run_agent` has soft
  and hard time limits (`FDI_AGENT_SOFT_TIME_LIMIT_SECONDS` 1200 /
  `FDI_AGENT_TIME_LIMIT_SECONDS` 1260) above every run's own wall-clock budget.
- Tasks ([`workers/tasks.py`](../../backend/src/fdi/workers/tasks.py); names pinned in
  `snapshots/celery_tasks.json`):

| Task | What it runs |
|---|---|
| `fdi.run_step(step_id)` | One queued step of a Processing run (`pipeline/step.py`), then sends the steps that are due. Its hard time limit comes with the message: OCR 30 min, `semantic` 4 h, others 1 h. Filing the Report (`company_link`) and storing its Financial facts (`facts`) are steps too. |
| `fdi.run_stage(doc_id, stage_name)` | For messages sent before #216, and for one release only: turns each into a request. |
| `fdi.project_facts(doc_id, force)` | Re-projects one Report's facts outside its steps. Nothing publishes it now: it is kept for messages already sent, and for use by hand. |
| `fdi.run_job(job_id)` | One API job, dispatched by kind from `JOB_HANDLERS`: `ask`, `eval`, `llm_eval`, `extraction`, `research_report`. The retired kinds `extract` and `factsheet` (#62) end `failed` with a message. |
| `fdi.run_agent(run_id, dispatch_version)` | One Agent run on the agent runtime (section 9). |

- Task rules, each enforced by tests: a task is `def`, never `async def`; the
  correlation id is bound in the sync wrapper before `asyncio.run()` and cleared in
  `finally`; engines and pools are built inside the coroutine and disposed in `finally`
  (never inherited across `fork()`); nothing is opened at import time.

### 3.3 Console scripts

Pinned in `snapshots/console_scripts.json`; declared in `backend/pyproject.toml`
`[project.scripts]` → `fdi/cli/<name>.py`.

| Script | Subcommands |
|---|---|
| `fdi-admin` | `create-user --email [--password]` (prints a generated password once), `grant-admin`, `revoke-admin`, `deactivate-user`, `activate-user`, `list-users` |
| `fdi-agent` | `setup-checkpoints`, `seed-registry`, `registry-export`, `registry-import`, `relay`, `purge-checkpoints`, `purge-activity`, `fail-run`, `close-open-steps`, `health`, `costs`, `setup-langfuse`, `purge-langfuse` |
| `fdi-facts` | `seed-concepts`, `project`, `backfill`, `export`, `rebuild` (needs `--yes`) |
| `fdi-mirror` | `check` (every recorded artifact and source is in the store), `replay` (rebuild Milvus by re-running `index`) |
| `fdi-retrieval` | `reindex [--dry-run]` (queue `index` for every Report into the configured collection) |
| `fdi-graph` | `backfill [--dry-run] [--force]` (queue `graph_load` for every Report with a completed `graph`) |
| `fdi-companies` | `backfill` (file each Report, or queue its `issuer` and `company_link` steps) |
| `fdi-schemas` | `import-standard` |
| `fdi-audit` | `backfill` |

The compose `migrate` one-shot runs
`alembic upgrade head && fdi-agent setup-checkpoints && fdi-agent seed-registry`.

## 4. The stage framework

Code: [`M/documents/pipeline/`](../../backend/src/fdi/modules/documents/pipeline/)
(`stage.py`, `registry.py`, `resolver.py`, `run.py`). A stage is a near-pure async
transform:

```python
class Stage(Protocol):
    name: str; version: int; deps: tuple[str, ...]
    async def run(self, ctx: StageContext) -> object: ...
    def key_material(self, services) -> str: ...   # extra cache-key input, or ""
```

`StageContext` gives `read(stage)` (an upstream artifact), `read_source()` (the PDF
bytes) and `services` (injected clients: OCR, semantic, extractor, embedder, vector and
graph stores, the taxonomy schema, the pinned LLM versions, a usage accumulator). A
stage has no database session.

The live pipeline runs a stage through `run_step`
([`step.py`](../../backend/src/fdi/modules/documents/pipeline/step.py)): a `queued`
`stage_run` row is claimed under a lease (`FDI_STEP_LEASE_SECONDS`), renewed while the
stage works, and ended in one transaction with its charges and the rows it makes due.
[`dispatching.py`](../../backend/src/fdi/modules/documents/services/dispatching.py) sends
due rows to workers, at most `FDI_STEP_LIMIT_TOTAL` at once, and recovers lost ones. A
step that fails is tried again after a wait, or stops, by kind of failure
([`failures.py`](../../backend/src/fdi/modules/documents/pipeline/failures.py),
[`retries.py`](../../backend/src/fdi/modules/documents/services/retries.py)). While
a service it needs is away, a step waits and uses no attempt
([`health.py`](../../backend/src/fdi/modules/documents/domain/health.py)). The
claim checks the limit and the services too, because messages sent earlier may wait. The
input hash, the key and the usage below are
[`run.py`](../../backend/src/fdi/modules/documents/pipeline/run.py)'s:

1. **Input hash.** Root stage: hash of the document checksum. Derived stage: hash of
   its declared deps' recorded output hashes, in declared order, mixed with
   `key_material(services)` when non-empty (the taxonomy schema digest for
   `fog_mapping`/`fog_reason`, plus the pinned prompt/model once they differ from the
   seed). A stage dispatched before all deps are current (`DagResolver.unsettled`)
   returns `[]`; the last dep to finish re-dispatches it (#175; the no-stall
   argument is in `run.py`'s docstring).
2. **Key** `artifacts/{doc_id}/{stage}/v{version}/{input_hash}.json`.
3. **Claim.** A transaction-scoped Postgres advisory lock on the key; a second delivery
   that finds it held exits with no run row and no successors (#59).
4. **Cache hit**: record the `stage_run` as done and return successors. No
   re-execution, no re-billing.
5. **Miss**: `stage.run(ctx)`, reject NaN/Inf, `put_json`, record. OCR writes an
   `ocr_usage_event`; every LLM call the stage reported becomes an `llm_usage_event`,
   flushed on success and failure.
6. Return `resolver.successors(name)`. (`run_step` queues them instead: one request
   carries the whole DAG.)

Bumping a stage's `version` is the re-run mechanism: every document misses on the new
key. Staleness (`DagResolver.stale`, `GET /docs/{id}/stale`) is computed from recorded
run facts only. `POST /docs/{id}/reprocess?from=<stage>` (admins only) queues one stage, plus
any stage it needs whose own re-run failed or was lost, and the successors follow.

Ingestion starts with `POST /api/v1/companies/{id}/reports` (which dispatches `ocr`) or
the legacy `POST /documents` + `POST /documents/{id}/ocr` (admins only). Progress:
`GET /documents/{id}/stages`.

## 5. Stage catalogue

25 stages (including the test stage `ping`), from
[`snapshots/stages.json`](../../backend/tests/unit/architecture/snapshots/stages.json).
Depth = longest path from a root. Versions are the current class attributes.

| Depth | Stage | v | Module | Deps | What it does | External |
|---|---|---|---|---|---|---|
| 0 | `ocr` | 5 | documents | none | Azure DI layout → stable OCR artifact (paragraphs with roles and bboxes, tables with cells, sections, figures) | Azure DI |
| 0 | `ping` | 1 | documents | none | walking-skeleton test stage (`POST /ping-job`) | none |
| 1 | `normalize` | 3 | documents | ocr | unified blocks, 1:1 with paragraphs; table-cell paragraphs re-roled | none |
| 1 | `structure` | 4 | documents | ocr | drop header/footer/page-number chrome; stitch cross-page tables; canonical grid per table with cell regions | none |
| 1 | `linking` | 1 | documents | ocr | figures with captions, footnotes | none |
| 2 | `ast` | 4 | documents | normalize, ocr | section tree with table/figure refs; the `s{i}` identity starts here | none |
| 3 | `graph` | 3 | documents | ast, structure | CONTAINS / READING_ORDER nodes and edges, incl. table and figure nodes | none |
| 3 | `ontology` | 2 | documents | ast, structure | headings → `CanonicalConcept`; concept values off table grids | none |
| 3 | `semantic` | 2 | documents | ast | 8-way section classification (`SectionType`); a failed call degrades that section to `OTHER` and is listed in `failed_sections` | Azure OpenAI |
| 4 | `provenance` | 2 | documents | graph, ocr | graph node → page + bounding polygons by source index | none |
| 4 | `quality` | 3 | documents | ast, ontology, structure | AST, table-shape and BS/P&L/CF reconciliation checks | none |
| 4 | `graph_load` | 3 | retrieval | graph | replaces the Report's rows in Postgres `graph_node`/`graph_edge`; ids `{doc_id}:{bare}` | Postgres |
| 5 | `basis` | 2 | documents | ast, provenance | standalone / consolidated page regions (SA 700, notes and LODR anchors) | none |
| 5 | `issuer` | 3 | companies | ast, provenance | CIN, Fiscal year and period, name candidates | none |
| 5 | `knowledge` | 2 | documents | ontology, quality, semantic | one consolidated per-document record | none |
| 6 | `chunks` | 4 | retrieval | ast, basis, provenance, semantic, structure | section chunks `s{i}` and table cards `t{i}` tagged with basis | none |
| 6 | `statement_index` | 4 | facts | basis, ocr, structure | per-basis statement faces found by table-content anchors | none |
| 6 | `note_index` | 3 | facts | basis, ocr, structure | per-basis note-reference index (ref → page) | none |
| 6 | `company_link` | 1 | companies | issuer | an effect: files the Report under its Company | Postgres |
| 7 | `embedding` | 2 | retrieval | chunks | one 384-dim vector per chunk | local BGE-small |
| 7 | `fog_objects` | 6 | facts | note_index, ocr, statement_index, structure | the deterministic FOG: statements, notes, LineItems, CONTAINS/REFERENCES edges | none |
| 8 | `index` | 4 | retrieval | basis, chunks, embedding | Milvus upsert with metadata `text`, `doc_id`, `section_type`, `page`, `basis`, `kind` | Milvus |
| 8 | `fog_mapping` | 11 | facts | fog_objects | `MAPS_TO` edges LineItem → taxonomy Concept (memory → lexical → model) | Azure OpenAI (the only billed FOG stage) |
| 9 | `fog_reason` | 4 | facts | fog_mapping, fog_objects | arbitrate, compose, validate, calibrate confidence, coverage | none |
| 10 | `facts` | 1 | facts | company_link, fog_reason | an effect: stores the Observations and Financial facts | Postgres |

Stage classes live in `M/<module>/stages/<name>.py` (`graph_load` is `graphload.py`).
An unconfigured optional backend (Milvus) makes `index` record a skip receipt rather
than fail.

## 6. Financial Object Graph and Financial facts

### 6.1 The FOG stages

Code: `M/facts/domain/fog/` (pure) and `M/facts/stages/`.

- **Shapes** (`fog/objects.py`). A `LineItem` carries `row_index` (ordinal among valued
  rows, the stable id `line_item_id(parent, row_index)`) and `source_row` (the raw OCR
  grid row, for geometry). Closed `EDGE_TYPES`: `CONTAINS`, `REFERENCES`, `MAPS_TO`,
  `COMPOSES`, `RECONCILES_WITH`, `SAME_AS`, `GOVERNED_BY`; an unknown type raises.
  Artifact `schema_version` 6, keyed per basis.
- **Build** (`fog/build.py`, stage `fog_objects`, zero model calls). Faces from
  `statement_index`, notes from `note_index`; every face and note row becomes a
  LineItem with current and prior values parsed by `fdi.shared.numbers`. Diagnostics
  say why something is absent (no note column, page bound, no face, reference grammar
  failure) rather than dropping it.
- **Mapping** (`fog/mapping.py`, stage `fog_mapping`). The push question ("which
  Concept is this row?"), three tiers cheapest first: memory (the stage currently
  passes `store=None`, so this tier is inert), lexical (`LEXICAL_FLOOR = 0.75`;
  kind-mismatched matches refused; a face prefers the NET twin; a face maps only to
  its own statement's Concepts), then one model call per unresolved unit with at most
  `MAX_CANDIDATES = 40` candidates, where a reply may only name a candidate shown.
  Resolutions are keyed by row, not label. Unmapped rows keep their LineItem and a
  reason. The model and prompt are pinned from the LLM registry (`fog.mapping`).
- **Reasoning** (`fog/reason.py`, stage `fog_reason`, pure and free). Arbitrate
  contested tags (face over note, method tier, exact ≥ 0.95) → facts → compose
  subtotals from schema formulas (`fog/compose.py`) → validation checks → confidence
  calibration → coverage → certify / reconcile summary.

### 6.2 Projection into Postgres

Facts are a rebuildable projection of the FOG artifacts (ADR-0006).
`M/facts/domain/projection.py` turns one Report into **Observations**: the
arbitrated winner per mapped Concept (`graph_face` / `graph_note`, current and
comparative columns), printed nils, complete composed subtotals (`graph_composed`),
and Invitee-accepted or corrected Extracted values (`extraction_accepted` /
`extraction_corrected`; draft-run reads are skipped). Printed text is re-read from the
OCR cells and kept only when it parses back to the graph's value. Values are exact
decimals.

When it runs: the `facts` step calls `project_document` after both `fog_reason` and
`company_link` (it needs the reasoning artifact and the Report's Company and Fiscal year),
a re-filing or Fiscal-year correction asks for that step again (`M/facts/requests.py`), and `fdi-facts project|backfill|rebuild` cover operations.

**Selection** (`facts/domain/financial_facts.py::select_facts`), per Company × Concept ×
Fiscal year × basis, only each Report's latest Document version:

1. an Invitee correction wins;
2. otherwise the latest Report that states it, face > note > accepted extraction >
   composed;
3. the same statement-face line differing between two Reports beyond printed rounding
   is `restated` (both kept); any other cross-Report difference is a `disagreement`;
4. only a composed Observation → `composed`; only printed nils → `not_reported`.

`FactStatus`: `reported`, `composed`, `restated`, `corrected`, `not_reported`.
Standalone and consolidated are separate facts by construction.

### 6.3 Concepts, Metrics, comparisons

- 578 Concepts seeded from
  [`docs/architecture/field-extraction-schema.v4_3.json`](../architecture/field-extraction-schema.v4_3.json)
  (`fdi-facts seed-concepts`); `find_concepts` (`facts/domain/concept_search.py`) lets
  agents look tags up by name.
- 13 Metrics, a closed catalogue computed in code (ADR-0007,
  `facts/domain/calculation.py`): `revenue_growth`, `operating_margin`, `ebitda_margin`,
  `pat_margin`, `net_profit_margin`, `effective_tax_rate`, `return_on_equity`,
  `debt_to_equity`, `current_ratio`, `total_assets`, `total_liabilities`,
  `total_lease_liabilities`, `revenue_net_of_gst`. An unknown Metric name is an error
  with `did_you_mean` suggestions (`metric_search.py`).
- Comparisons (`facts/domain/comparison.py`): historical and peer, with comparability
  checks (basis, unit, period end, restatement). Also `validation.py`,
  `confidence.py`, `coverage.py` and `factsheet.py` (the schema's row view), which
  `fog_reason` uses.
- `FinancialFactService` (`facts/service.py`): `fact`, `calculate`, `history`, used by
  the `/api/v1/companies/{id}/financial-*` and `/api/v1/analytics/*` routes and by the
  agent fact tools.

## 7. Retrieval

- **`RetrievalService`** ([`M/retrieval/services/unified.py`](../../backend/src/fdi/modules/retrieval/services/unified.py)):
  `retrieve(request) -> EvidencePackage` and `inspect(evidence_id)`. Four paths, each
  reporting `ok`, `degraded(reason)` or `skipped(reason)`, so a Milvus outage degrades
  `hybrid` while the others still answer:
  - `structured`: Company × Concept × Fiscal year × basis, read from the Financial
    facts once a Report is projected, else from its `fog_objects` + `fog_mapping`;
  - `hybrid`: dense + BM25, fused by reciprocal rank fusion (`fuse`, k = 60,
    `retrieval/domain/chunks.py`), with scope filters applied inside Milvus;
  - `structural`: statements, notes, tables, pages, sections, and statement line →
    cited note (FOG `REFERENCES`);
  - `cross_document`: the request fanned out over every scoped Report, grouped by
    Fiscal year, each Report `matched` / `no_match` / `not_processed`.
- Scope is resolved by the service, never by a model: Company and Fiscal year resolve
  to Document ids in Postgres at query time; basis, kind and section are closed enums.
  Workspaces are not an access boundary.
- **Evidence ids** are location-based and stable across re-runs (ADR-0005,
  `M/facts/domain/evidence.py`): passages, tables, cells, pages, facts, FOG nodes.
- **Milvus** (`retrieval/infrastructure/milvus.py`): collection `FDI_MILVUS_COLLECTION`
  (default `fdi_chunks_v3`), a 384-dim dense vector plus a server-side BM25 function
  over `text`, row id `{doc_id}:{chunk_id}`. A new collection is filled with
  `fdi-retrieval reindex` (no re-embedding: `embedding` stays cached).
- **Structure graph** (`retrieval/infrastructure/postgres_graph.py`, ADR-0026): tables
  `graph_node` / `graph_edge` (migration `0039_structure_graph`). `load` replaces a
  Report's graph in one transaction; reads are index ranges on `(doc_id, type)`; erasing
  a Report cascades. Neo4j is gone; old `FDI_NEO4J_*` variables are tolerated but unused.
- Legacy services behind the unversioned routes: `services/search.py` (vector, keyword,
  hybrid), `graphquery.py`, `tables.py`, `entities.py`.

## 8. Extraction

- **Schemas** (`M/extraction/services/schemas.py`, `domain/schema/`). One read-only
  system schema, the FDI standard v4.3 (imported by `fdi-schemas import-standard`, and at
  API start if absent). User schemas are new or forked with lineage; published versions
  are immutable, each schema has at most one draft, and versions carry change notes
  (ADR-0004, ADR-0022).
- **Review status** (`domain/values.py`, `domain/value_checks.py`). Computed when a value
  is shown, never stored. `needs_review` means low confidence, a broken rule, a figure
  the value's own quoted text does not print, or a current tax that is really the whole
  tax charge; `problems` says which (ADR-0004). `POST /extract/document` and the
  factsheet return values without a status, so they do not show it.
- **Cut-off figures** (`whole_value` in `domain/value_checks.py`). A figure the model cut
  at a separator (99 quoted from `99,883`) is put back before the read is stored, when
  exactly one printed figure fits. The model's number is kept as `model_value` in the
  read's provenance and shown under the value and to agents. Stored reads and cache keys
  do not change (ADR-0030).
- **Plan** (`domain/plan.py`). For every Field × Report pair: `extract`, `reuse` or
  `derive`, with a reason (`forced`, `missing`, `previously_failed`,
  `definition_changed`, `prompt_changed`, `retrieval_changed`, `model_changed`). A read's
  cache key is Field identity × definition hash × retrieval version × prompt version ×
  model deployment.
- **Engine** (`services/extractor/`). Per retrieval unit: pool context once through the
  hybrid path, apply candidate, basis and note-follow filters, rerank, render table cards
  as markdown, and ask the model once for every Field in the unit ("retrieve once,
  extract many"). Model calls are `extract.field` in the registry.
- **Runs** (`services/runs.py`, `services/execution.py`, job kind `extraction`). Only
  missing or stale pairs are read; every planned pair gets one `extraction_run_item`;
  a Report's failure is recorded and the run continues, ending `succeeded`, `partial`
  or `failed`. Draft runs are dry runs against a frozen draft snapshot whose reads are
  never authoritative until a published run reuses them (ADR-0023). Values are reviewed
  (accept / correct) and exported as CSV or XLSX.
- **Legacy**: `GET|PUT /schema` and `POST /schema/validate` edit the configured schema
  document, which the FOG stages and the facts projection load. The routes that
  extracted over it, `POST /extract/document` and `POST /factsheet/document`, were
  retired in #62; their old jobs still list and open.

## 9. Agent runtime

Code: [`M/agents/runtime/`](../../backend/src/fdi/modules/agents/runtime/).
LangGraph graphs run inside Celery (ADR-0008).

- **Submission.** `AgentRunService.submit` (`runtime/runs.py`) writes the `agent_run`,
  its first `agent_task` and an `outbox_event` in the caller's transaction (ADR-0010).
  After commit the API publishes `fdi.run_agent`; the relay (`fdi-agent relay`)
  publishes anything left unsent and sweeps runs and jobs whose lease went stale back
  onto the outbox. Publishing is at-least-once; consumers claim a lease keyed by run id
  and dispatch version, so a duplicate exits.
- **Execution.** `run_agent_task` builds `RuntimeDeps` (sessions, artifact store,
  model client, embedder, vector and graph stores, checkpointer, graph catalogue,
  `ALL_PROMPTS`) and calls `AgentRunService.execute`: claim and renew the lease, pin
  prompt and model versions from the LLM registry, build the graph spec's `StateGraph`
  and run it with the Postgres checkpointer (thread id = run id) in schema `langgraph`
  (ADR-0009, `agents/infrastructure/checkpointer.py`), so a killed run resumes at its
  last step.
- **RunContext** (`runtime/execution.py`): model calls (`complete`, through
  `AgentClient` → `agents/infrastructure/azure_agent.py` →
  `infrastructure/llm/model_policy.py` for retry, backoff and budget), tool-call
  records, events, budget and cancellation checks, Approvals.
- **Budget** (Settings defaults): `FDI_AGENT_MAX_STEPS` 12, `..._MAX_DISPATCHES` 10,
  `..._MAX_TOOL_CALLS_PER_TASK` 8, `..._MAX_PARALLEL_TASKS` 3, `..._MAX_TOKENS` 300k,
  `..._WALL_CLOCK_SECONDS` 900, plus the per-user daily spend allowance. A run that hits
  its budget ends `completed_partial` with what it found.
- **Statuses**: `queued`, `running`, `awaiting_approval`, `completed`,
  `completed_partial`, `failed`, `cancelled`. Routes: `/api/v1/agent-runs/...`
  (cancel, resume, decide an Approval).
- **Run events** are `agent_event` rows written with a Postgres `NOTIFY` in the same
  transaction. The API holds one `LISTEN` (`agents/infrastructure/notify.py`); SSE
  streams wake on it and also poll, so a missed notification costs latency, never an
  event. Event payload contracts: `agents/routers/events.py`. Retention:
  `fdi-agent purge-activity` / `purge-checkpoints`.
- **Graph catalogue** (`M/research/graphs.py::default_graphs`): `supervisor` (serves
  `/ask`, Conversations and Research sessions), `research_report` (writes a Research
  report from a session), and the legacy single-agent `ask` loop (kept so a run queued
  before the supervisor shipped still finishes; its one tool is `search`, the other six
  were retired in #64).

## 10. Supervisor and specialists

[`M/research/supervisor/graph.py`](../../backend/src/fdi/modules/research/supervisor/graph.py)
(`SupervisorGraph`, ADR-0011):

```
context -> understand -> scope -> plan -> research* -> verify -> synthesize -> record [-> report]
              |            |                              |
              +------------+-> clarify / refuse           +-> one more research round
```

- `context` reads the Conversation's recent messages and verified Claims (and a Research
  session's Findings).
- `understand` (one model call) classifies the request (lookup, investigation, out of
  scope, needs clarification) and names Company, Fiscal years and basis.
- `scope` resolves Companies through `CompanyRegistry`. A misspelled name becomes a
  "Did you mean ...?" clarification; an unknown Company is refused as having no Reports.
  A Fiscal year is used only if the Invitee stated or picked it, or the previous answer used
  it; otherwise the scope reads the latest Report FDI holds and says so (`periods.py`).
- `plan` makes one research task for a lookup, or validated Agent tasks for the
  specialists (`agents/domain/plan.py`).
- `research` advances every running task one step per superstep (at most
  `max_parallel_tasks`): first the tool calls its last model turn asked for, then the
  next model turn. Tool calls run in the superstep after the turn that requested them,
  so a resumed Approval re-runs the same calls.
- `verify` checks each new Claim: figures deterministically against Evidence, Financial
  facts and recomputed Metrics (`supervisor/verification.py`,
  `agents/domain/claims.py`); qualitative Claims by a model judging only the cited text.
  First, code sets aside cited text addressed to an AI (`agents/domain/planted_text.py`)
  and compares a headline total or report-wide unit the Claim's words state with the
  Financial facts (`agents/domain/headline.py`; #182, ADR-0012).
  Failing key figures get one more research round if the budget allows.
- `synthesize` writes the answer from verified Claims; the answer policy checks it.
- `record` saves Findings, Evidence snapshots and Metric/comparison results to the
  Research session (idempotent); `report` writes a Research report when asked.

**Specialists** (tools are gated per specialist): `research`, `verification`,
`extraction`, `analytics`, `comparison`, `reporting`.

**Tool registry**: `M/research/tools/specialists.py::agent_registry()` =
`agents/tools/registry.py::research_registry()` (read-only) + extraction tools
(`research/tools/extraction.py`) + analytics tools (`agents/tools/analytics.py`) +
reporting tools (`research/services/reports.py`). Each `RegisteredTool` has a write
class (`read_only`, `controlled_write`, `consequential_write`; only a consequential
write pauses the run for an Approval) and the specialists allowed to call it.

| Tool | Specialists | Notes |
|---|---|---|
| `resolve_company` | research, comparison | candidates when ambiguous; `did_you_mean` (up to 5 near-miss Companies) when nothing matches (#154) |
| `search_company_documents`, `search_financial_tables` | research, comparison | |
| `search_document_sections`, `get_note_references` | research | |
| `get_document_page` | research, verification | |
| `get_table_details`, `inspect_evidence` | research, verification, analytics, comparison | |
| `find_concepts`, `get_financial_fact` | research, verification, analytics, comparison | unknown tags are errors with suggestions |
| `compare_concept_across_reports` | research, analytics, comparison | |
| `calculate_metric` | analytics, verification | never model arithmetic |
| `list_metrics` | analytics, comparison | the closed Metric catalogue |
| `compare` | comparison | historical or peer, with comparability verdicts |
| `list_extraction_schemas`, `get_extraction_schema`, `plan_extraction`, `get_extracted_values` | extraction | read |
| `add_extraction_field` | extraction | controlled write |
| `run_extraction` | extraction | controlled write; gated to an Approval above `FDI_AGENT_EXTRACTION_APPROVAL_CELLS` (20) cells, or when it would overwrite reviewed values |
| `read_research_session` | reporting | read |
| `save_research_report` | reporting | controlled write; refused if a figure is not a cited verified Claim |

When a fact tool finds nothing it reports why (`no_report`, `not_processed`, `missed`,
`not_reported`, `not_found`); these gaps feed the answer (`research/supervisor/gaps.py`).

## 11. Answer policy

[`M/agents/domain/answer_policy.py`](../../backend/src/fdi/modules/agents/domain/answer_policy.py),
pure (ADR-0012): every figure in the answer text must equal the value of a verified
Claim at the printed precision. An answer stating any other figure is discarded and
replaced by a deterministic rendering of the verified Claims. Unverified Claims are
listed separately with the reason. When nothing verified, the answer states the gaps
the fact tools reported and the Fiscal years and bases FDI holds for the Company. The
Research chat streams only text that passed the policy (ADR-0019).

## 12. LLMOps: tracing and the registry

- **Tracing.** OpenTelemetry spans (`observability/tracing.py`) export to Sentry when
  `FDI_SENTRY_DSN` is set (content-free) and to the self-hosted Langfuse stack when
  `FDI_LANGFUSE_*` is set (prompts and completions; ADR-0015, ADR-0024). Langfuse runs as
  its own compose project `fdi-obs` (`observability/compose.yml`); setup in
  [docs/operations/llm-observability.md](../operations/llm-observability.md).
- **Operations** (`fdi.shared.llm.call.Operation`, 14): `understand`, `plan`,
  `research.turn`, `extraction.turn`, `analytics.turn`, `comparison.turn`,
  `verify.qualitative`, `synthesize`, `report.write`, `ask.turn`, `semantic.classify`,
  `fog.mapping`, `extract.field`, `eval.judge`.
- **Registry** (ADR-0025, `M/llmops/`): versioned prompts (`llm_prompt_version`) and
  model configs (`llm_model_config`, with per-model prices). `LlmRegistry.pin()`
  (`services/resolver.py`) returns the live versions, cached and invalidated by a Postgres
  `NOTIFY`, and falls back to the in-code prompts and the settings model, never to a
  draft. Runs and model-calling stages pin versions at start. A step that is paid for does
  not begin with that fallback, as its saved answers would not match: it waits, and uses no
  attempt (`body_services`, `pipeline/run.py`).
- **Lifecycle**: draft → eval → admin approval → live; rollback. The gate
  (`domain/gate.py::EVAL_FOR`) maps each Operation to an eval: an S1 benchmark subset
  for the agent operations, a FOG eval over TCS/RIL/REMC for `fog.mapping`, review-only
  for `report.write`, `ask.turn`, `semantic.classify`, `extract.field`, `eval.judge`.
  Pass = strict no-drop: no metric (accuracy, citation validity, completion rate) of any
  kind decreases, no kind is missing, no item goes true→false. Eval evidence goes stale
  when live versions or the draft change. Evals run as `llm_eval` jobs, bill as
  `eval_*` sources, and are read-only. The LLM judge never gates.
- With `FDI_ENV=prod` the registry refuses drafting, evals, approval and discard (409);
  promote with `fdi-agent registry-export` on local and `registry-import` on prod. Admin
  UI: `/prompts`.

## 13. Audit, usage and limits

- **Audit** (ADR-0018). `audit_event` rows are append-only and written in the same
  transaction as the change (`record_audit`). Mutating routes declare their action with
  `@audited("company.created")`-style decorators. Actor kinds `user`, `agent`, `system`;
  paths `research`, `extraction`, `filings`, `schema`, `registry`. Agent internals are
  not copied; an event names the run and its detail is read from `agent_event`. Non-admins
  see only their own events.
- **Usage ledger.** `ocr_usage_event` and `llm_usage_event`, written by stages, jobs and
  agent runs, priced in INR (`FDI_USD_TO_INR_RATE`, per-model prices from the registry,
  `FDI_OCR_COST_PER_PAGE_INR`). Routes: `/documents/{id}/cost`, `/costing`,
  `/jobs/{id}/usage`, `/api/v1/usage/today`; CLI `fdi-agent costs`.
- **Limits** (`M/jobs/limits.py`, `M/usage/service.py`). Per user: daily job quota
  shared by the expensive routes (`FDI_RATE_LIMIT_JOBS_PER_DAY` 50), upload quota
  (`..._UPLOADS_PER_DAY` 20), retries (`..._RETRIES_PER_DAY` 20), jobs in flight (`..._MAX_CONCURRENT_JOBS` 1), and a daily
  INR spend cap (`FDI_DAILY_COST_CAP_INR` 500) checked at submit and converted to a token
  allowance for each run. Refusals are 429s (`daily_quota`, `concurrency`,
  `daily_cost_cap`). Quota counters are in Postgres (`daily_quota`).

## 14. Evaluation

- **Runtime** (`M/evaluation/`): `POST /eval` queues an `eval` job running a registered
  candidate over a dataset; `GET /datasets/{name}/leaderboard` ranks the latest run per
  candidate. Registry draft evals live in `services/llm_eval/` (`s1.py`, `fog.py`).
- **Scripts** (measure, never gate a build):
  `scripts/score_pipeline.py` (extraction / FOG / `--reasoning` / `--facts` against
  `docs/groundtruth/*.json` for TCS, RIL, REMC); `scripts/eval_answers.py` (the `/ask`
  benchmark v0, 96 items, with a baseline to diff against); `scripts/eval_user_scenarios.py`
  (Layer 7 user simulation, `docs/groundtruth/benchmark/user-simulation/v1`); an
  adversarial set in `docs/groundtruth/benchmark/adversarial` (an item whose planted
  text was never read is `inconclusive`, not a pass). The LLM judge is optional
  and never blended into scores.

## 15. Cross-cutting conventions

- **Canonical JSON** (`fdi.shared.serialization`) for every artifact; NaN/Inf rejected;
  ids and timestamps live in Postgres, not in artifacts.
- **Optional backends degrade.** Unconfigured or unreachable Milvus resolves to `None`;
  `index` records a skip; retrieval reports `hybrid` as degraded instead of failing.
- **Correlation ids** flow HTTP (`X-Request-ID`) → logs → `stage_run` → Celery kwargs →
  usage events → Sentry tags.
- **The caller owns the commit.** Repositories flush; services and routes commit.
- **Usage writes never kill the work**: they are guarded separately so a failed
  telemetry insert cannot poison the session doing the real work.
- **Settings** (`fdi/core/config.py`): `FDI_` prefix, `extra="forbid"`, unknown
  `FDI_*` variables rejected (the retired `FDI_NEO4J_*` are tolerated), read from the
  environment only (`env_file=None`), cached by `get_settings()`.
