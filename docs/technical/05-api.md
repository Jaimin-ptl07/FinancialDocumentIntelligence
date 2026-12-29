# 05 · API Reference: every endpoint

> Part of the FDI technical documentation set ([index](README.md)). FastAPI app
> `fdi.main:app`; the route table is assembled in
> [`backend/src/fdi/api/router.py`](../../backend/src/fdi/api/router.py). The tables in
> section 3 are generated from the route-table snapshot
> [`backend/tests/unit/architecture/snapshots/routes.json`](../../backend/tests/unit/architecture/snapshots/routes.json),
> which a unit test keeps byte-identical to the live app (order included). Regenerated
> 2026-12-12.

---

## 1. Totals

| | Operations | Distinct paths |
|---|---|---|
| Whole app | **159** | 135 |
| Under `/api/v1` | **112** | 91 |
| Legacy, unversioned | 47 | 44 |
| Public (no token) | 5 | 5 |

By method: GET 84, POST 53, DELETE 9, PUT 7, PATCH 6. The `/api/v1` numbers match the
committed OpenAPI document [`frontend/lib/api/v1-openapi.json`](../../frontend/lib/api/v1-openapi.json).

## 2. Conventions

### Auth

- **Five public routes**: `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`,
  `GET /health`, `GET /ready`. Every other route requires
  `Authorization: Bearer <access token>` (ADR-0002).
- The gate (`fdi.modules.identity.require_access_token`) rides each `include_router`
  call in `api/router.py`, not each route, so a new route on a gated router is gated
  by default. `backend/tests/unit/architecture/test_public_routes.py` asserts that
  exactly these five routes lack it.
- Access token: HS256 JWT, lifetime `FDI_AUTH_ACCESS_TTL_SECONDS` (about 15 minutes),
  kept in memory by the UI. Refresh token: opaque value in an httpOnly cookie, rotated
  on every `/auth/refresh`. There is no sign-up route; users are created with
  `fdi-admin create-user`.
- Admin-only: every `/api/v1/admin/llm-registry/...` route takes `AdminUserDep`
  (403 unless the user's admin flag is set, `fdi-admin grant-admin`). The audit log
  returns everyone's events to an admin and only the caller's own events to others.

### Errors: RFC 9457 problem+json

Every error is `application/problem+json` with `type`, `title`, `status`, `detail`
and, when a correlation id is bound, `instance` (`urn:uuid:<id>` for a UUID id,
otherwise `urn:fdi:request:<id>`). 422 validation errors carry the field errors as an
extension member; unhandled exceptions become an opaque 500 and are logged with the
cause ([`api/errors.py`](../../backend/src/fdi/api/errors.py)).

### Correlation ids

Send `X-Request-ID` or let `CorrelationIdMiddleware`
([`api/middleware.py`](../../backend/src/fdi/api/middleware.py)) mint one. An unusable
value (for example longer than 36 characters) is a 400. The id is echoed on the
response and travels through logs, `stage_run` rows, Celery task kwargs and usage
events.

### CORS

`FDI_CORS_ORIGINS` (default `["http://localhost:3000"]`), credentials allowed, so the
browser can send the refresh cookie. Exposed headers: `RateLimit-Limit`,
`RateLimit-Remaining`, `RateLimit-Reset`, `Retry-After`, `X-Audit-Truncated`.

### Metered routes, quotas and 202 jobs

Expensive work is admitted through `fdi.modules.jobs.submit_job`
([`jobs/submission.py`](../../backend/src/fdi/modules/jobs/submission.py)): per-user
daily quota (Redis), a cap on jobs in flight, and the daily spend cap. The metered
routes are `POST /ask`, `POST /eval`, `POST /extract/document`,
`POST /factsheet/document`, `POST /api/v1/extractions` (and its `/retry`),
`POST /api/v1/conversations/{id}/messages`, `POST /api/v1/research/{id}/messages` and
`POST /api/v1/research-reports`. Uploads (`POST /documents`,
`POST /api/v1/companies/{id}/reports`) have their own daily quota.

- A metered success carries `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset`.
- A refusal is a 429 problem+json whose `reason` is `daily_quota`, `concurrency` or
  `daily_cost_cap` (see [`jobs/limits.py`](../../backend/src/fdi/modules/jobs/limits.py)
  and [`usage/service.py`](../../backend/src/fdi/modules/usage/service.py)).
- These routes answer **202** with a job or run id. The row and an `outbox_event` row
  commit with the request (transactional outbox, ADR-0010) and are published to Celery
  after commit. Poll `GET /jobs/{id}` and `GET /jobs/{id}/result` for API jobs, or
  follow the Agent run's events (below).

### Server-sent events

Two endpoints stream Run events (`agent_event` rows, woken by Postgres `NOTIFY`):

- `GET /api/v1/agent-runs/{run_id}/events`
- `GET /api/v1/conversations/{conversation_id}/events`

Without `Accept: text/event-stream` (or `?stream=true`) they return a page of
events; with it they stream. A reconnect resumes from
`Last-Event-ID` (or `?after=`) with no gap; keep-alives are sent while idle. The
frontend reads them with `fetch`, not `EventSource`, so it can send the Bearer token
(ADR-0014). The chat streams only answer text that passed the answer policy
(ADR-0019). Event payload contracts:
[`agents/routers/events.py`](../../backend/src/fdi/modules/agents/routers/events.py).

### `/api/v1` versus legacy routes

- `/api/v1` is the product API the Next.js frontend uses: one router module per
  resource, included on `v1_router` in `api/router.py`.
- The 47 unversioned routes are the original pipeline, retrieval, extraction and
  evaluation surface (`/documents`, `/retrieve`, `/ask`, `/extract/document`,
  `/schema`, `/eval`, ...). They remain, behind the same token gate, and are used by
  scripts and tests. Note `POST /documents` does **not** start processing; call
  `POST /documents/{id}/ocr`. Uploading into a Company
  (`POST /api/v1/companies/{id}/reports`) dispatches OCR itself.

### No Swagger UI; OpenAPI is generated offline

The app sets `docs_url`, `redoc_url` and `openapi_url` to `None`: an anonymous
`/openapi.json` would list every protected route. The `/api/v1` document is built
offline from `v1_router` alone ([`api/openapi.py`](../../backend/src/fdi/api/openapi.py)):

```bash
cd backend
uv run python -m fdi.api.openapi > ../frontend/lib/api/v1-openapi.json
cd ../frontend
pnpm gen:api     # openapi-typescript -> lib/api/v1.d.ts
pnpm check:api   # fails if the generated types drift from the committed snapshot
```

`backend/tests/unit/test_v1_openapi_snapshot.py` fails when the committed document is
stale, so a backend shape change cannot land without the frontend types moving with it.
The full app's OpenAPI (legacy routes included) is frozen separately in
`backend/tests/unit/architecture/snapshots/openapi_full.json`.

### Adding a route

Put the handler in the owning module's `router.py` / `routers/`, include it in
`api/router.py` (registration order matters: a literal path such as `/jobs/active`
must come before `/jobs/{id}`), then regenerate the snapshots on purpose:
`FDI_FREEZE_UPDATE=1 uv run pytest tests/unit/architecture -q`, plus the OpenAPI and
frontend types above for a `/api/v1` route. See
[modular-monolith.md section 7](../architecture/modular-monolith.md).

## 3. Routes

Listed in registration order within each group (the order FastAPI matches in).
"Success" is the route's declared status code. "Owner" is the router module under
`backend/src/fdi/modules/` (or `backend/src/fdi/` for `api/routers/...`). Paths under
`/api/v1` are written in full.

### 3.1 Public: auth and probes (5)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| POST | `/auth/login` | 200 | `identity/router` | public; email + password -> access token, sets the httpOnly refresh cookie |
| POST | `/auth/refresh` | 200 | `identity/router` | public; rotates the refresh cookie, returns a new access token |
| POST | `/auth/logout` | 204 | `identity/router` | public; revokes the refresh token, clears the cookie |
| GET | `/health` | 200 | `api/routers/health` | public; liveness, touches nothing |
| GET | `/ready` | 200 | `api/routers/health` | public; `{postgres, s3, broker}`, 503 if any is false |

### 3.2 Jobs (legacy, unversioned) (5)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| POST | `/ping-job` | 202 | `documents/router` | walking-skeleton: a document row + the `ping` stage |
| GET | `/jobs` | 200 | `jobs/router` | the caller's API jobs |
| GET | `/jobs/{job_id}` | 200 | `api/routers/job_results` | job status (falls back to a ping job's stage run) |
| GET | `/jobs/{job_id}/result` | 200 | `api/routers/job_results` | job result, re-validated with the owning module's view |
| GET | `/jobs/{job_id}/usage` | 200 | `documents/router` | LLM spend of one of the caller's jobs so far |

### 3.3 Documents and pipeline control (legacy) (15)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| GET | `/docs/{doc_id}/stale` | 200 | `documents/router` | stale stages, from recorded run facts only |
| POST | `/docs/{doc_id}/reprocess` | 202 | `documents/router` | `?from=<stage>`; successors chain themselves |
| POST | `/documents` | 201 | `documents/router` | legacy upload (PDF, size cap, checksum dedup); does NOT start the pipeline |
| GET | `/documents/{doc_id}` | 200 | `documents/router` |  |
| GET | `/documents` | 200 | `documents/router` |  |
| DELETE | `/documents/{doc_id}` | 204 | `companies/routers/erase` | erase a Report from MinIO, Milvus and Postgres (graph rows cascade); erase hooks rebuild facts |
| POST | `/documents/{doc_id}/ocr` | 202 | `documents/router` | dispatch `ocr`; the whole DAG chains from it |
| POST | `/documents/{doc_id}/semantic` | 202 | `documents/router` |  |
| POST | `/documents/{doc_id}/embedding` | 202 | `documents/router` |  |
| POST | `/documents/{doc_id}/graph_load` | 202 | `documents/router` |  |
| GET | `/documents/{doc_id}/stages` | 200 | `documents/router` | latest run per stage; what the UI polls |
| GET | `/documents/{doc_id}/artifacts/{stage}` | 200 | `documents/router` | raw artifact JSON of the latest completed run |
| GET | `/documents/{doc_id}/cost` | 200 | `documents/router` |  |
| GET | `/documents/{doc_id}/cost/events` | 200 | `documents/router` |  |
| GET | `/documents/{doc_id}/file` | 200 | `documents/router` | source PDF proxied through the API |

### 3.4 Retrieval, structure graph and entities (legacy) (12)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| POST | `/search` | 200 | `retrieval/router` | raw vector probe |
| POST | `/retrieve/vector` | 200 | `retrieval/router` |  |
| POST | `/entities/resolve` | 200 | `companies/routers/entities` | corpus-wide doc-vector clustering |
| GET | `/entities/{doc_key}/timeline` | 200 | `retrieval/router` |  |
| POST | `/entities/compare` | 200 | `retrieval/router` |  |
| GET | `/documents/{doc_id}/tables` | 200 | `retrieval/router` |  |
| GET | `/documents/{doc_id}/concepts/{concept}` | 200 | `retrieval/router` |  |
| POST | `/retrieve/keyword` | 200 | `retrieval/router` | Milvus BM25 channel |
| POST | `/retrieve` | 200 | `retrieval/router` | hybrid dense + BM25 (RRF) |
| POST | `/graph/neighbors` | 200 | `retrieval/router` | 1-hop neighbours from the Postgres structure graph |
| GET | `/documents/{doc_id}/graph/structure` | 200 | `retrieval/router` |  |
| GET | `/documents/{doc_id}/graph/reading-order` | 200 | `retrieval/router` |  |

### 3.5 Ask, schema document and extraction (legacy) (6)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| POST | `/ask` | 202 | `research/routers/ask` | queues an `ask` job that runs the supervisor graph (metered); poll `/jobs/{id}/result` |
| POST | `/extract/document` | 202 | `extraction/routers/schema_document` | queues an `extract` job; 409 until `index` is done (metered) |
| POST | `/factsheet/document` | 202 | `extraction/routers/schema_document` | queues a `factsheet` job, `?format=json|xbrl` (metered) |
| GET | `/schema` | 200 | `extraction/routers/schema_document` |  |
| PUT | `/schema` | 200 | `extraction/routers/schema_document` | optimistic concurrency on `base_version` (409 on mismatch) |
| POST | `/schema/validate` | 200 | `extraction/routers/schema_document` |  |

### 3.6 Evaluation, analytics and costing (legacy) (4)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| POST | `/eval` | 202 | `evaluation/routers/evals` | queues an `eval` job (metered) |
| GET | `/datasets/{name}/leaderboard` | 200 | `evaluation/routers/evals` |  |
| GET | `/analytics` | 200 | `api/routers/analytics` | corpus totals and per-stage throughput (app-level router) |
| GET | `/costing` | 200 | `documents/router` | corpus spend by source and document |

### 3.7 /api/v1 Companies, Reports and Workspaces (23)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| GET | `/api/v1/companies` | 200 | `companies/routers/companies` |  |
| POST | `/api/v1/companies` | 201 | `companies/routers/companies` |  |
| PATCH | `/api/v1/companies/{company_id}` | 200 | `companies/routers/companies` |  |
| GET | `/api/v1/companies/{company_id}/identifiers` | 200 | `companies/routers/companies` |  |
| POST | `/api/v1/companies/{company_id}/identifiers` | 201 | `companies/routers/companies` |  |
| DELETE | `/api/v1/companies/{company_id}/identifiers/{identifier_id}` | 204 | `companies/routers/companies` |  |
| GET | `/api/v1/companies/{company_id}/changes` | 200 | `companies/routers/companies` |  |
| GET | `/api/v1/companies/{company_id}` | 200 | `companies/routers/companies` |  |
| GET | `/api/v1/companies/{company_id}/reports` | 200 | `companies/routers/companies` |  |
| POST | `/api/v1/companies/{company_id}/reports` | 201 | `companies/routers/companies` | upload into a Company (upload quota); auto-dispatches `ocr`; 409 with `existing_report` when the stated Fiscal year already has a Report and `replaces` does not name it (#183) |
| DELETE | `/api/v1/companies/{company_id}/reports/{doc_id}` | 204 | `companies/routers/companies` |  |
| GET | `/api/v1/reports/awaiting-confirmation` | 200 | `research/routers/reports` | Reports the issuer stage could not file, or whose Fiscal year another Report holds |
| GET | `/api/v1/reports/{doc_id}` | 200 | `research/routers/reports` |  |
| PUT | `/api/v1/reports/{doc_id}/company` | 200 | `research/routers/reports` | file / re-file a Report; re-projects its facts; 409 with `existing_report` as for an upload |
| PUT | `/api/v1/reports/{doc_id}/fiscal-year` | 200 | `research/routers/reports` | correct the Fiscal year; re-projects its facts; 409 with `existing_report` as for an upload |
| GET | `/api/v1/reports/{doc_id}/changes` | 200 | `research/routers/reports` |  |
| POST | `/api/v1/workspaces` | 201 | `companies/routers/workspaces` |  |
| GET | `/api/v1/workspaces` | 200 | `companies/routers/workspaces` |  |
| GET | `/api/v1/workspaces/{workspace_id}` | 200 | `companies/routers/workspaces` |  |
| PATCH | `/api/v1/workspaces/{workspace_id}` | 200 | `companies/routers/workspaces` |  |
| DELETE | `/api/v1/workspaces/{workspace_id}` | 204 | `companies/routers/workspaces` |  |
| PUT | `/api/v1/workspaces/{workspace_id}/companies/{company_id}` | 200 | `companies/routers/workspaces` |  |
| DELETE | `/api/v1/workspaces/{workspace_id}/companies/{company_id}` | 200 | `companies/routers/workspaces` |  |

### 3.8 /api/v1 Extraction schemas (18)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| GET | `/api/v1/extraction-schemas` | 200 | `extraction/routers/schemas` |  |
| POST | `/api/v1/extraction-schemas` | 201 | `extraction/routers/schemas` |  |
| POST | `/api/v1/extraction-schemas/{schema_id}/fork` | 201 | `extraction/routers/schemas` | fork with lineage |
| GET | `/api/v1/extraction-schemas/{schema_id}` | 200 | `extraction/routers/schemas` |  |
| PATCH | `/api/v1/extraction-schemas/{schema_id}` | 200 | `extraction/routers/schemas` |  |
| GET | `/api/v1/extraction-schemas/{schema_id}/versions` | 200 | `extraction/routers/schemas` |  |
| GET | `/api/v1/extraction-schemas/{schema_id}/versions/latest` | 200 | `extraction/routers/schemas` |  |
| GET | `/api/v1/extraction-schemas/{schema_id}/versions/{version}` | 200 | `extraction/routers/schemas` |  |
| GET | `/api/v1/extraction-schemas/{schema_id}/versions/{version}/diff` | 200 | `extraction/routers/schemas` |  |
| POST | `/api/v1/extraction-schemas/{schema_id}/versions/{version}/restore` | 200 | `extraction/routers/schemas` |  |
| GET | `/api/v1/extraction-schemas/{schema_id}/draft` | 200 | `extraction/routers/schemas` |  |
| PUT | `/api/v1/extraction-schemas/{schema_id}/draft` | 200 | `extraction/routers/schemas` |  |
| POST | `/api/v1/extraction-schemas/{schema_id}/draft/validate` | 200 | `extraction/routers/schemas` |  |
| POST | `/api/v1/extraction-schemas/{schema_id}/draft/discard` | 200 | `extraction/routers/schemas` |  |
| POST | `/api/v1/extraction-schemas/{schema_id}/draft/fields` | 201 | `extraction/routers/schemas` |  |
| PATCH | `/api/v1/extraction-schemas/{schema_id}/draft/fields/{field_id}` | 200 | `extraction/routers/schemas` |  |
| DELETE | `/api/v1/extraction-schemas/{schema_id}/draft/fields/{field_id}` | 200 | `extraction/routers/schemas` |  |
| POST | `/api/v1/extraction-schemas/{schema_id}/draft/publish` | 201 | `extraction/routers/schemas` | draft -> new immutable version |

### 3.9 /api/v1 Extraction runs and Extracted values (12)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| POST | `/api/v1/extractions/plan` | 200 | `extraction/routers/extractions` | which Field x Report pairs would be read or reused, and in how many model calls (`model_calls`, at most `max_model_calls`); reads nothing |
| POST | `/api/v1/extractions` | 202 | `extraction/routers/extractions` | queues an `extraction` job (metered); a draft run is a dry run |
| GET | `/api/v1/extractions` | 200 | `extraction/routers/extractions` |  |
| GET | `/api/v1/extractions/compare` | 200 | `extraction/routers/extractions` |  |
| GET | `/api/v1/extractions/{run_id}` | 200 | `extraction/routers/extractions` |  |
| POST | `/api/v1/extractions/{run_id}/retry` | 202 | `extraction/routers/extractions` | metered, like create |
| GET | `/api/v1/extractions/{run_id}/results` | 200 | `extraction/routers/extractions` | Reports x Fields, `?format=csv` |
| GET | `/api/v1/extractions/{run_id}/export` | 200 | `extraction/routers/extractions` | `?format=csv|xlsx` |
| GET | `/api/v1/extractions/{run_id}/reports/{doc_id}/record` | 200 | `extraction/routers/extractions` |  |
| GET | `/api/v1/reports/{doc_id}/extracted-values` | 200 | `extraction/routers/extractions` |  |
| POST | `/api/v1/extracted-values/{read_id}/review` | 200 | `extraction/routers/extractions` | accept or correct a value |
| GET | `/api/v1/extracted-values/{read_id}/reviews` | 200 | `extraction/routers/extractions` |  |

### 3.10 /api/v1 Retrieval and Evidence (2)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| POST | `/api/v1/retrieval` | 200 | `retrieval/router` | `RetrievalService.retrieve`: structured / hybrid / structural / cross_document |
| GET | `/api/v1/evidence/{evidence_id}` | 200 | `retrieval/router` | `RetrievalService.inspect` |

### 3.11 /api/v1 Financial facts and analytics (7)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| GET | `/api/v1/companies/{company_id}/financial-facts` | 200 | `facts/router` |  |
| GET | `/api/v1/companies/{company_id}/financial-facts/{concept}/{fiscal_year}` | 200 | `facts/router` |  |
| GET | `/api/v1/companies/{company_id}/financial-history` | 200 | `facts/router` |  |
| GET | `/api/v1/analytics/metrics` | 200 | `facts/router` | the closed Metric catalogue |
| POST | `/api/v1/analytics/calculate` | 200 | `facts/router` |  |
| POST | `/api/v1/analytics/compare-periods` | 200 | `facts/router` |  |
| POST | `/api/v1/analytics/compare-companies` | 200 | `facts/router` |  |

### 3.12 /api/v1 Agent runs (7)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| GET | `/api/v1/agent-runs` | 200 | `agents/routers/runs` |  |
| GET | `/api/v1/agent-runs/{run_id}` | 200 | `agents/routers/runs` |  |
| GET | `/api/v1/agent-runs/{run_id}/tasks` | 200 | `agents/routers/runs` |  |
| GET | `/api/v1/agent-runs/{run_id}/events` | 200 | `agents/routers/runs` | page of Run events, or SSE with `Accept: text/event-stream` |
| POST | `/api/v1/agent-runs/{run_id}/cancel` | 202 | `agents/routers/runs` |  |
| POST | `/api/v1/agent-runs/{run_id}/resume` | 202 | `agents/routers/runs` |  |
| POST | `/api/v1/agent-runs/{run_id}/approvals/{approval_id}` | 202 | `agents/routers/runs` | approve or reject a paused write |

### 3.13 /api/v1 Conversations (Research chat) (8)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| POST | `/api/v1/conversations` | 201 | `research/routers/conversations` |  |
| GET | `/api/v1/conversations` | 200 | `research/routers/conversations` |  |
| GET | `/api/v1/conversations/{conversation_id}` | 200 | `research/routers/conversations` |  |
| PATCH | `/api/v1/conversations/{conversation_id}` | 200 | `research/routers/conversations` |  |
| DELETE | `/api/v1/conversations/{conversation_id}` | 204 | `research/routers/conversations` |  |
| POST | `/api/v1/conversations/{conversation_id}/messages` | 202 | `research/routers/conversations` | queues a supervisor Agent run (metered); 202 with run id |
| GET | `/api/v1/conversations/{conversation_id}/messages` | 200 | `research/routers/conversations` |  |
| GET | `/api/v1/conversations/{conversation_id}/events` | 200 | `research/routers/conversations` | page of Run events, or SSE with `Accept: text/event-stream` |

### 3.14 /api/v1 Research sessions and Research reports (17)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| POST | `/api/v1/research` | 201 | `research/routers/research` |  |
| GET | `/api/v1/research` | 200 | `research/routers/research` |  |
| GET | `/api/v1/companies/{company_id}/research` | 200 | `research/routers/research` |  |
| GET | `/api/v1/research/{session_id}` | 200 | `research/routers/research` |  |
| PATCH | `/api/v1/research/{session_id}` | 200 | `research/routers/research` |  |
| DELETE | `/api/v1/research/{session_id}` | 204 | `research/routers/research` |  |
| GET | `/api/v1/research/{session_id}/findings` | 200 | `research/routers/research` |  |
| GET | `/api/v1/research/{session_id}/findings/{finding_id}` | 200 | `research/routers/research` |  |
| GET | `/api/v1/research/{session_id}/evidence` | 200 | `research/routers/research` |  |
| GET | `/api/v1/research/{session_id}/results` | 200 | `research/routers/research` |  |
| POST | `/api/v1/research/{session_id}/messages` | 202 | `research/routers/research` | follow-up run in a Research session (metered) |
| GET | `/api/v1/analytics/results/{result_id}` | 200 | `research/routers/research` |  |
| GET | `/api/v1/comparisons/results/{result_id}` | 200 | `research/routers/research` |  |
| POST | `/api/v1/research-reports` | 202 | `research/routers/research` | queues a `research_report` job (metered) |
| GET | `/api/v1/research-reports` | 200 | `research/routers/research` |  |
| GET | `/api/v1/research-reports/{report_id}` | 200 | `research/routers/research` |  |
| GET | `/api/v1/research-reports/{report_id}/export` | 200 | `research/routers/research` | download the report |

### 3.15 /api/v1 Usage and Audit log (4)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| GET | `/api/v1/usage/today` | 200 | `usage/router` | the caller's spend today vs the daily cap |
| GET | `/api/v1/audit-events` | 200 | `audit/router` | own events; an admin sees everyone's |
| GET | `/api/v1/audit-events/export` | 200 | `audit/router` | CSV export |
| GET | `/api/v1/audit-events/{event_id}` | 200 | `audit/router` |  |

### 3.16 /api/v1 LLM registry (admin only) (14)

| Method | Path | Success | Owner | Notes |
|---|---|---|---|---|
| GET | `/api/v1/admin/llm-registry/context` | 200 | `llmops/router` |  |
| GET | `/api/v1/admin/llm-registry/operations` | 200 | `llmops/router` |  |
| GET | `/api/v1/admin/llm-registry/prompts/{name}` | 200 | `llmops/router` |  |
| GET | `/api/v1/admin/llm-registry/prompts/{name}/versions/{version}` | 200 | `llmops/router` |  |
| GET | `/api/v1/admin/llm-registry/models/{op}` | 200 | `llmops/router` |  |
| GET | `/api/v1/admin/llm-registry/evals/{eval_id}` | 200 | `llmops/router` |  |
| PUT | `/api/v1/admin/llm-registry/prompts/{name}/draft` | 200 | `llmops/router` |  |
| PUT | `/api/v1/admin/llm-registry/models/{op}/draft` | 200 | `llmops/router` |  |
| POST | `/api/v1/admin/llm-registry/models/{op}/test-call` | 200 | `llmops/router` |  |
| POST | `/api/v1/admin/llm-registry/{kind}/{name}/draft/eval` | 202 | `evaluation/routers/registry_eval` | admin; queues an `llm_eval` job |
| GET | `/api/v1/admin/llm-registry/{kind}/{name}/draft/eval/estimate` | 200 | `evaluation/routers/registry_eval` |  |
| POST | `/api/v1/admin/llm-registry/{kind}/{name}/draft/approve` | 200 | `llmops/router` | admin; only after a passing, non-stale eval (or review-only op) |
| DELETE | `/api/v1/admin/llm-registry/{kind}/{name}/draft` | 204 | `llmops/router` |  |
| POST | `/api/v1/admin/llm-registry/{kind}/{name}/rollback` | 200 | `llmops/router` | admin |
