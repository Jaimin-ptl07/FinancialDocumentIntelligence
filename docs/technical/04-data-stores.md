# 04 · Data Stores — Schemas, Keys, and Artifact Shapes

> Part of the FDI technical documentation set ([index](README.md)). Refreshed 2026-12-12
> against `main`. Four stores: **Postgres** (every application record, the Financial facts
> projection, the structure graph, agent state), **MinIO** (every artifact body and
> uploaded PDF), **Milvus** (the hybrid retrieval index), **Redis** (the Celery result
> backend, where nothing is stored). Neo4j was removed in 2026-12 (see §5).

---

## 1. Postgres

### 1.1 Where the tables are defined

Each business module owns its tables in `backend/src/fdi/modules/<module>/models.py`
(ADR-0027). All models share one SQLAlchemy `Base`; the authoritative list of tables and
columns is the metadata snapshot
[`backend/tests/unit/architecture/snapshots/metadata.json`](../../backend/tests/unit/architecture/snapshots/metadata.json)
(50 tables), which a unit test compares against the live models. CI also runs
`alembic check`, so models and migrations cannot drift apart.

Conventions:

- Primary keys are mostly `String(36)` UUIDs; a few tables use natural or composite keys
  (`concept.tag`, `agent_event(run_id, seq)`, `graph_edge(source_id, target_id, type)`).
- Closed vocabularies are `String` columns with a CHECK constraint, not Postgres enums.
- JSONB columns hold small structured records (agent plans, claims, extraction values,
  audit details). Document *content* still lives in MinIO.
- Timestamps are server-side (`now()`).
- Most Report-derived tables reference `document.id` with `ON DELETE CASCADE` (graph,
  facts observations/projections/validations, extraction reads), so erasing a Report
  removes them in the same transaction. `stage_run` and the usage events do not cascade;
  `DocumentRepository.delete` removes them explicitly (§1.4).

### 1.2 Tables by module

Modules are listed low to high, matching the import-linter layering.

**identity** — users and sessions

| Table | Key columns / notes |
|---|---|
| `app_user` | `email` (unique), `password_hash` (argon2id), `active`, `is_admin`. Created only via `fdi-admin create-user` (no self-signup). |
| `refresh_token` | `user_id` → `app_user`, `token_hash`, `expires_at`, `revoked_at`. Backs the rotating httpOnly refresh cookie. |

**audit**

| Table | Key columns / notes |
|---|---|
| `audit_event` | `occurred_at`, `user_id`, `actor_kind` ∈ `user/agent/system`, `path` ∈ `research/extraction/filings/schema/registry`, `action`, `subject_type`/`subject_id`, `company_id`, `summary`, `details` (JSONB, ≤ 16 KiB), `request_id`. Unique `(source_table, source_id)` for backfilled rows (`fdi-audit backfill`). Append-only, written in the same transaction as the change it records (ADR-0018). |

**llmops** — prompt/model registry (ADR-0025)

| Table | Key columns / notes |
|---|---|
| `llm_prompt_version` | `prompt_name` + `version` (unique together), `text`, `hash`, `status` ∈ `draft/live/retired/discarded`, `origin` ∈ `seed/screen/code/import`, `created_by`, `approved_by`, `eval_run_id`, `promotion_evidence` (JSONB). |
| `llm_model_config` | `operation` + `version` (unique together), `deployment`, `model`, `temperature`, `input_usd_per_mtok`, `output_usd_per_mtok`, and the same status/origin/approval columns. |
| `llm_eval_run` | `kind` ∈ `prompt/model`, `draft_row_id`, `operation`, `versions`/`plan`/`verdict`/`scores` (JSONB), `status` ∈ `queued/running/passed/failed`, `include_judge`, `estimate_inr`, `cost_inr`, `report_key` (MinIO, §2), `api_job_id`. |

**usage** — Azure cost ledger

| Table | Key columns / notes |
|---|---|
| `ocr_usage_event` | `doc_id`, `stage_run_id`, `page_count`, `azure_model`, `duration_ms`. |
| `llm_usage_event` | `source` (CHECK, 23 values: pipeline `semantic_classify`/`fog_mapping`, `extract_document` (every field-extraction call), legacy `ask_agent`, `agent_supervisor` plus one per specialist, `eval_*` mirrors of those, `eval_judge`, `registry_test`), `model`, `input_tokens`, `output_tokens`, `duration_ms`, `status` ∈ `ok/failed`; nullable links `doc_id`, `stage_run_id`, `api_job_id`, `agent_run_id`, `agent_task_id`, `user_id`; observability columns `operation`, `prompt_name`/`prompt_version`/`prompt_hash`, `deployment`, `model_version`, `finish_reason`, `tool_calls`, `error_kind`, `trace_id`, `span_id`; `model_config_version` and `cost_usd` (migration 0034). Rows from before 0034 have no `cost_usd` and are priced at read time from Settings. |

**jobs**

| Table | Key columns / notes |
|---|---|
| `api_job` | Async API work. `kind` ∈ `ask/extract/factsheet/eval/extraction/research_report/llm_eval` (`extract` and `factsheet` only on rows from before #62), `status` ∈ `queued/running/succeeded/failed`, `params`/`result` (JSONB), `lease_token`, `heartbeat_at`. |
| `outbox_event` | Transactional outbox (ADR-0010). `topic` ∈ `agent_run/api_job`, `payload` (JSONB), `published_at`, `attempts`, `last_error`, `available_at`. Drained by `fdi-agent relay` (the `outbox-relay` service). |
| `idempotency_key` | The answer to a request sent with an `Idempotency-Key` (#231): PK `(user_id, route, key)`, `request_hash`, `status_code`, `body` (JSON), `created_at`. Kept for 24 hours. |

**documents** — Reports and the stage DAG

| Table | Key columns / notes |
|---|---|
| `document` | One uploaded PDF (a Report). `checksum` (sha256, unique, dedup key), `filename`, `byte_size`, `content_type`, `doc_key` + `version` (filing family and re-upload number), `company_id` → `company`, `fiscal_year`, `period_start`/`period_end`, `report_type`, `link_status` ∈ `linked/awaiting_confirmation/unidentified`, `link_method`, `fiscal_year_method`. |
| `stage_run` | One stage execution: `doc_id`, `stage_name`, `stage_version`, `input_hash`, `output_hash`, `artifact_key` (MinIO), `status` ∈ `queued/running/done/failed`, `error`, `error_kind` and `attempt`, `available_at` (a retry is a `queued` row that is due later), `owed_since` (when it was first due, if it could not start then or an outage had it queued again), `correlation_id`. |
| `service_health` | The circuit breaker of each outside service (migration 0043): `service` (`azure_ocr`, `azure_openai`, `object_store`, `vector_store`), `state` ∈ `closed/open/testing`, `failures` in a row, `retry_at`, `cooldown_seconds`, `unavailable_since`, `test_step_id`, `last_error`. No row means closed. |

**companies** — Company identity (ADR-0003: one CIN, one Company)

| Table | Key columns / notes |
|---|---|
| `company` | `cin` (unique), `name`, `sector`. |
| `company_identifier` | NSE symbol / BSE code / ISIN / alias: `kind`, `value`, normalised `key` (unique per kind). Cascades with the Company. |
| `company_change` | Append-only history of manual Company edits (`action`, `detail` JSONB). `RESTRICT` FK, so a Company with history cannot be deleted. |
| `report_link_change` | Append-only history of confirming or correcting a Report's Company or Fiscal year, and of confirming that it replaces another Report (`replace_report`). |
| `workspace`, `workspace_company` | A user's working set of Companies. A focus list only, never an access boundary. |

**facts** — Financial facts projection (ADR-0006: rebuildable from artifacts)

| Table | Key columns / notes |
|---|---|
| `concept` | `tag` (PK), `name`, `statement`, `period_kind`, `source_version`. Seeded from `docs/architecture/field-extraction-schema.v4_3.json` (`fdi-facts seed-concepts`). |
| `financial_observation` | One value read from one Report: `doc_id`, `company_id`, `basis`, `concept`, `fiscal_year`, `report_column`, `source`, `value`, `printed`, `currency`/`scale`/`unit`/`unit_source`, `normalised`, `page`, `table_index`, `line_item`, `evidence_id`, `validation`, `confidence`, `inputs` (JSONB), `extracted_value_id` → `field_read` (accepted extraction values). Unique per `(doc_id, concept, fiscal_year, basis, report_column, source)`. |
| `financial_fact` | The selected value per `(company_id, concept, fiscal_year, basis)` (unique): `status`, `selected_observation_id`, `value`, `normalised`, `unit`, `restated` + `restatement_original_id`, `disagreement_original_id`, `derived_observation_id`, `observation_ids` (JSONB). |
| `financial_projection` | Per-Report projection status: `doc_id` (PK), `projection_key`, `status`, `reason`, `observation_count`, `diagnostics` (JSONB). |
| `financial_validation` | Per-Report validation results: `rule_id`, `kind`, `severity`, `passed`, `expected`/`actual`/`delta`/`tolerance`. |

**retrieval** — structure graph (ADR-0026)

| Table | Key columns / notes |
|---|---|
| `graph_node` | `id` (PK, `{doc_id}:{bare_id}`), `doc_id`, `type` ∈ `document/section/paragraph/table/figure`, `label`. |
| `graph_edge` | PK `(source_id, target_id, type)`, `type` ∈ `CONTAINS/READING_ORDER`, `doc_id`. Both endpoints cascade from `graph_node`; all rows cascade from `document`. See §5. |

**extraction** — schemas, runs and reads (ADR-0004, 0022, 0023)

| Table | Key columns / notes |
|---|---|
| `extraction_schema` | `owner_user_id`, `name`, `description`, `standard_key` (unique; set on the read-only system schema), `forked_from_schema_id` + `forked_from_version` (fork lineage). |
| `extraction_schema_version` | Immutable published version: `schema_id` + `version` (unique), `definition_hash`, `review_threshold`, `groups` (JSONB), `field_count`, `notes`, `published_by`. |
| `extraction_field` | One Field in one version: `field_id`, `position`, `name`, `tag`, `origin`, `definition_hash`, `definition` (JSONB). |
| `extraction_schema_draft` | At most one draft per schema (`schema_id` is the PK): `base_version`, `revision`, `fields`/`groups` (JSONB). |
| `extraction_run` | `schema_id`, then either `schema_version_id` or `is_draft` + `draft_snapshot` (a CHECK enforces exactly one); `status` ∈ `queued/running/succeeded/partial/failed`, `field_ids`/`forced_field_ids`/`counts` (JSONB), `retry_of`, `api_job_id`. |
| `extraction_run_report` | Per-Report status within a run. |
| `extraction_run_item` | Per `(run, doc, field)` decision: `action`, `reason`, `outcome`, `read_id`. |
| `field_read` | One Field × Report read: `cache_key`, `definition_hash`, `prompt_version`, `retrieval_version`, `model`, `status`, `value` (JSONB), `confidence`, `basis`, `provenance` (JSONB; `model_value` in it is the model's own number where FDI put a cut-off figure back, ADR-0030), `superseded_at`. Reused until stale. |
| `value_review` | A reviewer's decision on a read: `action`, `value` (JSONB), `note`. |

**agents** — agent runtime and chat (ADR-0008 to 0012)

| Table | Key columns / notes |
|---|---|
| `agent_run` | One run: `user_id`, `company_id`, `conversation_id`, `research_session_id`, `api_job_id`, `graph`, `request`, `intent`, `status` ∈ `queued/running/awaiting_approval/completed/completed_partial/failed/cancelled`, `stop_reason`, `plan`/`budget`/`result`/`versions`/`activity_summary` (JSONB), step/dispatch/tool-call/token counters, `lease_token`, `heartbeat_at`, `cancel_requested_at`, `last_event_seq`, `checkpoint_purged_at`, `trace_parent`. |
| `agent_task` | A specialist task: `specialist`, `description`, `status` (includes `needs_review`), `dependencies` (JSONB), `attempts`, `result_ref`. |
| `agent_event` | PK `(run_id, seq)`; `type`, `payload` (JSONB). The run's event stream; writers `NOTIFY fdi_agent_event` so SSE streams wake up. Pruned by `fdi-agent purge-activity`, which keeps a summary on the run. |
| `agent_tool_invocation` | Tool audit: `tool`, `write_class` ∈ `read_only/controlled_write/consequential_write`, `arguments`/`result` (JSONB), `status`, `evidence_count`, `duration_ms`. |
| `agent_approval` | Human approval of a consequential write: `tool_call_key`, `action`, `arguments_summary`, `status` ∈ `pending/approved/rejected/withdrawn`, `decided_by`, `note` (≤ 1000 chars). |
| `conversation` | `user_id`, `company_id`, `company_ids` (≤ 10), `title` + `title_source` ∈ `default/auto/user`, `last_seq`. |
| `conversation_message` | `seq`, `role` ∈ `user/assistant`, `kind` ∈ `question/answer/clarification/refusal/failure`, `text`, `run_id`, `claims`/`not_verified`/`citations`/`scope` (JSONB). |

There is no separate claims table: verified and unverified Claims are stored as JSONB on
`conversation_message` and `research_finding`.

**research** — Research sessions and reports (ADR-0013)

| Table | Key columns / notes |
|---|---|
| `research_session` | `user_id`, `company_id`, `conversation_id`, `title`, `status` ∈ `active/archived`. |
| `research_finding` | `finding_key`, `type` ∈ `figures/explanation/analysis/comparison/extraction`, `status` ∈ `verified/partially_verified/not_verified`, `claims`/`concepts`/`fiscal_years`/`evidence_ids` (JSONB). |
| `evidence_snapshot` | A frozen copy of an Evidence item a session relied on: `evidence_id`, `kind`, `doc_id`, `page`, `section`, `basis`, `location` (JSONB), `content`. |
| `analytics_result` / `comparison_result` | Saved metric computations and comparisons (`mode` ∈ `historical/peer`, `measure_kind` ∈ `concept/metric`). |
| `research_report` | `kind` ∈ `financial_analysis/multi_year_comparison/management_discussion_summary/risk_summary/custom`, `status` ∈ `generating/ready/failed`, `body` (JSONB), `exports` (JSONB map of MinIO keys). |
| `agent_write` | Idempotency record of agent writes: PK `(run_id, write_key)`, `kind`, `target_id`. |

**evaluation**

| Table | Key columns / notes |
|---|---|
| `eval_run` | `candidate_name`/`candidate_version`, `dataset_name`/`dataset_version`, `metric_name`, `aggregate`. A new row per run. |
| `eval_case_result` | `eval_run_id`, `case_id`, `score`. |

### 1.3 The `langgraph` schema

LangGraph's Postgres checkpointer keeps agent graph state in its own tables in a separate
`langgraph` schema (ADR-0009,
[`modules/agents/infrastructure/checkpointer.py`](../../backend/src/fdi/modules/agents/infrastructure/checkpointer.py)).
Alembic does not manage them: `fdi-agent setup-checkpoints` creates the schema and runs
the saver's own migrations (idempotent; the compose `migrate` service runs it after
`alembic upgrade head`). The checkpointer connects with psycopg 3 and
`search_path=langgraph`; the rest of the app uses asyncpg. `agent_run` holds the
application record. `fdi-agent purge-checkpoints` removes old checkpoints; a purged failed
run can no longer be resumed.

### 1.4 Erasing a Report

`erase_report` in
[`modules/companies/services/filings.py`](../../backend/src/fdi/modules/companies/services/filings.py)
serves both the Company-scoped delete and legacy `DELETE /documents/{id}`. It deletes the
MinIO prefixes `artifacts/{doc_id}/` and `extractions/{doc_id}/`, runs registered erase
hooks (Milvus vectors), then `DocumentRepository.delete` removes usage events, stage runs
and the `document` row; graph, facts and extraction-read rows go by cascade. After commit,
the facts hook re-derives the Company's Financial facts from the remaining Reports.

### 1.5 Alembic

`backend/alembic/versions/` holds 38 migrations, head **`0039_structure_graph`**. There is
no `0025` (0026 revises 0024). The compose `migrate` one-shot runs
`alembic upgrade head && fdi-agent setup-checkpoints && fdi-agent seed-registry` on every
`up`; `api` and the workers wait for it to succeed.

| Range | What it added |
|---|---|
| 0001–0009 | Walking skeleton: `document`, `stage_run`, eval tables, usage events (the early `jobs` and `chunk` tables were created and later dropped) |
| 0010–0013 | `app_user`/`refresh_token`, `api_job`, usage-event job link, `eval_judge` source |
| 0014–0018 | `company`, Report metadata on `document`, identifiers, workspaces, link confirmation |
| 0019–0020 | Extraction schemas; Financial facts |
| 0021–0026 | Agent runtime, conversations, observation units, research sessions, agent hardening |
| 0027–0032 | `audit_event`, research chat, company sector, approval note, schema lineage, draft runs |
| 0033–0038 | LLMOps: usage observability columns, prompt/model registry, `llm_eval_run`, audit `registry` path, `registry_test` source, promotion evidence |
| 0039 | `graph_node` / `graph_edge` (replaces Neo4j) |

---

## 2. MinIO — artifact store

One bucket, `FDI_S3_BUCKET` (default `artifacts`), created at API start. Client code:
[`infrastructure/storage/artifact_store.py`](../../backend/src/fdi/infrastructure/storage/artifact_store.py).

| Key | Contents | Written by |
|---|---|---|
| `documents/{sha256}.pdf` | Uploaded PDF, content-addressed | `modules/documents/services/intake.py` |
| `artifacts/{doc_id}/{stage}/v{version}/{input_hash}.json` | One canonical-JSON body per stage execution; same key means cache hit | `modules/documents/domain/keys.py` (`artifact_key`) |
| `extractions/{doc_id}/v{n}/{schema_hash}.json` | Old `/extract/document` records; nothing writes them since #62, erasing a Report deletes them | `modules/companies/services/filings.py` (erase) |
| `schema/field-extraction-schema.json` | Legacy editable schema behind `GET/PUT /schema` | `modules/extraction/services/schema_store.py` |
| `research-reports/{report_id}/report.{md,html}` | Research report exports | `modules/research/services/reports.py` |
| `eval/{llm_eval_run_id}/report.md`, `eval/{llm_eval_run_id}/{side}/artifacts/…` | LLMOps eval report and the `fog_mapping` bodies the eval produced | `modules/evaluation/services/llm_eval/` |
| `ground-truth/{name}/v{version}.json` | Eval datasets | `modules/evaluation/repositories/datasets.py` |

Extraction exports (CSV/XLSX from `GET /extractions/{id}/export`) are built in the
response and not stored. Presigned download URLs are signed by a second client built for
`FDI_S3_PUBLIC_ENDPOINT` (a host-reachable address), with TTL
`FDI_ARTIFACT_URL_TTL_SECONDS`.

### 2.1 Stage artifacts

`input_hash` is sha256 of the dependencies' output hashes (or of the PDF checksum for
`ocr`), plus any stage key material. Any change to an artifact's shape must bump the
emitting stage's `version`; otherwise the old body keeps being served from cache. The
dependency graph is in
[`backend/tests/unit/architecture/snapshots/stages.json`](../../backend/tests/unit/architecture/snapshots/stages.json).

| Stage (version) | Module | Body, in brief |
|---|---|---|
| `ocr` (5) | documents | Stable subset of Azure DI `AnalyzeResult`: pages, paragraphs with roles/regions/spans, tables with cells and regions, sections, figures |
| `normalize` (3) | documents | Unified blocks, re-roled table cells |
| `structure` (4) | documents | Blocks plus repaired tables (headers/footers, cross-page stitching, canonical grids) |
| `linking` (1) | documents | Figure, caption and footnote links |
| `ast` (4) | documents | Title and sections with paragraphs, table and figure refs |
| `graph` (3) | documents | Typed nodes and `CONTAINS`/`READING_ORDER` edges |
| `ontology` (2), `quality` (3), `knowledge` (2) | documents | Ontology tags, quality signals, knowledge summary |
| `semantic` (2) | documents | Section classification (Azure OpenAI); records `failed_sections` |
| `provenance` (2) | documents | Page and bounding regions per node |
| `basis` (2) | documents | Standalone/consolidated page regions and a default basis |
| `issuer` (3) | companies | Issuer identity (CIN) used to file the Report under a Company |
| `graph_load` (3) | retrieval | Receipt with node/edge counts; the write to `graph_node`/`graph_edge` is the point |
| `chunks` (4) | retrieval | Section chunks `s{i}` and table cards `t{i}` with text, heading, page and section type |
| `embedding` (2) | retrieval | BGE-small vectors (384-dim) per chunk |
| `index` (4) | retrieval | Receipt `{upserted: N}` or `{skipped: "vector_store not configured"}` |
| `statement_index` (4), `note_index` (3) | facts | Per-basis statement faces and note index |
| `fog_objects` (6) | facts | Per-basis statements, notes, line items, edges, diagnostics |
| `fog_mapping` (11) | facts | Per-basis `MAPS_TO` edges with proofs, unmapped rows, diagnostics (the only billed FOG stage) |
| `fog_reason` (4) | facts | Facts, contested, composed, checks, coverage, confidence |
| `ping` (1) | documents | Test stage |

---

## 3. Milvus — hybrid retrieval index

Collection `FDI_MILVUS_COLLECTION` (default **`fdi_chunks_v3`**, vector schema v3),
defined in
[`modules/retrieval/infrastructure/milvus.py`](../../backend/src/fdi/modules/retrieval/infrastructure/milvus.py):

| Field | Type | Notes |
|---|---|---|
| `id` | VARCHAR(512) PK | `{doc_id}:{chunk_id}` |
| `vector` | FLOAT_VECTOR(`FDI_EMBED_DIM`, default 384) | AUTOINDEX, COSINE |
| `text` | VARCHAR(65535), analyzer `standard` | Citation text and BM25 input |
| `sparse` | SPARSE_FLOAT_VECTOR | SPARSE_INVERTED_INDEX / BM25, filled by a Milvus BM25 `Function` over `text` |
| `doc_id`, `chunk_id` | VARCHAR(64) | |
| `section_type` | VARCHAR(64), nullable | |
| `heading` | VARCHAR(1024), nullable | |
| `page` | INT64, nullable | |
| `basis` | VARCHAR(32) | Page basis from the `basis` artifact (`unknown` when none). New in v3 |
| `kind` | VARCHAR(16) | `table` for `t…` chunks, otherwise `passage`. New in v3 |

Milvus cannot add fields or the BM25 function to a live collection, so a schema change
means a new collection name plus `fdi-retrieval reindex`. The store refuses to use an
older collection that lacks `basis`/`kind` and names the fix in the error. If
`FDI_MILVUS_URI` is unset, the store is `None`: the API still starts, `index` records a
skip, and retrieval paths that need vectors degrade. If it is set but Milvus is down, the
API also starts and those paths degrade (search routes answer 503); the store connects on
its first use, so they recover without a restart, also after a crash mid-life. The `index` stage and a Report delete
fail while Milvus is down and can be retried.
`fdi-mirror replay` rebuilds Milvus from stored artifacts (needed once with the laptop
compose file, see [07-setup-and-operations](07-setup-and-operations.md)).

---

## 4. Redis

Redis (`FDI_RESULT_BACKEND`) is configured as the Celery result backend, but tasks ignore
their results (`task_ignore_result`), so publishing and running them never touches it. A
Redis outage does not block uploads, questions or processing.

The per-user daily quotas are Postgres rows
(`daily_quota`, [`modules/usage/repository.py`](../../backend/src/fdi/modules/usage/repository.py)):
one fixed-window counter per (bucket, user, window), aligned to the epoch (default window
86400 s, so quotas reset at 00:00 UTC) and timed by the database, spent with one
`INSERT ... ON CONFLICT DO UPDATE ... WHERE count < limit`. The relay's hourly purge drops
windows older than 7 days. Settings: `FDI_RATE_LIMIT_JOBS_PER_DAY`,
`FDI_RATE_LIMIT_UPLOADS_PER_DAY`, `FDI_RATE_LIMIT_RETRIES_PER_DAY`. The in-flight job cap is counted from `api_job` and the
daily spend cap from `llm_usage_event`.

---

## 5. Structure graph in Postgres

The `graph` stage builds a per-Report tree of document → section → paragraph/table/figure
nodes with `CONTAINS` and `READING_ORDER` edges. `graph_load` (v3) writes it through
`PostgresGraphStore`
([`modules/retrieval/infrastructure/postgres_graph.py`](../../backend/src/fdi/modules/retrieval/infrastructure/postgres_graph.py)):

- `load` replaces a Report's graph in one transaction (delete, then bulk insert), so it is
  idempotent. Unknown node or edge types are rejected before anything is written. Edges
  whose endpoints are not among the loaded nodes are dropped and logged as
  `graph.dangling_edges`.
- Reads (`neighbors`, `document_structure`, `reading_order`) are one-hop index-range
  queries on `(doc_id, type)`.
- Erasing a Report needs no graph call: the rows cascade from `document`.
- `fdi-graph backfill [--dry-run] [--force]` loads graphs for existing Reports.

*Historical note:* until 2026-12 the graph was projected into Neo4j. ADR-0026 replaced it
with these two tables (migration 0039) because the graph is a two-level tree read one hop
at a time. Retired `FDI_NEO4J_*` variables are still tolerated by Settings so old `.env`
files do not break boot.

---

## 6. The shared identity across stores

```
AST section i  ->  graph node {doc_id}:s{i}  ->  chunk s{i}  ->  Milvus id {doc_id}:s{i}
               ->  provenance[node_id].bounding_regions
```

The id is created in `ast` and reused unchanged in the graph tables, the `chunks`
artifact and Milvus, so a vector hit maps to its graph node and page geometry without a
join table. Table cards use `t{i}` the same way.
