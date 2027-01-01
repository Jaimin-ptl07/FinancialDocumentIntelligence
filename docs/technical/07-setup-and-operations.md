# 07 · Setup, Configuration & Operations

> Part of the FDI technical documentation set ([index](README.md)). Refreshed 2026-12-12
> against `main`. How to stand the stack up locally, configure it, get a first user and a
> first Report in, run the tests and gates, and what CI checks. Deeper runbooks live in
> `docs/operations/` (§10).

---

## 1. Prerequisites

| Tool | Version | Why |
|---|---|---|
| Docker Desktop | WSL2 backend on Windows | Runs the stack via Compose |
| uv | 0.11.28 (pinned in CI and `backend/Dockerfile`) | Python package manager and runner |
| Python | 3.13 (`>=3.13,<3.14`) | Backend; `uv python install 3.13` |
| Node.js | 24 | Frontend (CI and images use Node 24) |
| pnpm | 9.15.9 via corepack (`corepack enable`) | Frontend package manager |
| `docker login ghcr.io` | — | The MinIO image is a private, digest-pinned mirror on GHCR (ADR-0001) |

Cloud services, needed for real processing (the stack boots without them):

- **Azure Document Intelligence** — OCR (`prebuilt-layout`).
- **Azure OpenAI** — section classification, FOG mapping, extraction, the research agents.

Embeddings are local (BGE-small via fastembed, 384-dim); the backend image bakes the
model weights at build time.

---

## 2. First-time setup

```powershell
Copy-Item .env.example .env
# Edit .env: set FDI_AUTH_SECRET, and the Azure endpoints/keys for real runs.
python -c "import secrets; print(secrets.token_urlsafe(32))"   # a value for FDI_AUTH_SECRET

# Create the bind-mount data dirs Windows-side (COMPOSE_DATA_ROOT points at them)
"postgres","minio","redis","rabbitmq","etcd","milvus" | ForEach-Object {
    New-Item -ItemType Directory -Force "F:/fdi-data/$_" | Out-Null
}

docker login ghcr.io
docker compose -f docker/compose.yml --env-file .env --profile ui up -d
```

For host-side development outside Docker: `uv sync --project backend` and, in
`frontend/`, `pnpm install`.

### 2.1 Boot rules that are easy to get wrong

1. **`--env-file .env` is required.** With `-f docker/compose.yml` the Compose project
   directory becomes `docker/`, so without it the repo-root `.env` is not read and every
   `FDI_*` variable arrives empty. Some examples in `docs/operations/` omit the flag; add
   it.
2. **No stray `FDI_*` variables in your shell.** Compose substitutes shell values over
   the file. Inside the app, Settings also rejects any unknown `FDI_` variable at start
   (retired `FDI_NEO4J_*` names are tolerated).
3. **`COMPOSE_DATA_ROOT` is a path the Docker daemon sees**, not a Windows path. The
   example `/run/desktop/mnt/host/f/fdi-data` is the Docker Desktop VM's view of
   `F:\fdi-data`. Create the directories Windows-side first.

### 2.2 Local port remaps (`docker/compose.override.yml`)

`docker/compose.override.yml` is **not in the repository** — it is a gitignored, local
file for host-port remaps when other software already holds the default ports. Compose
does not load it automatically when you pass `-f`, so add it explicitly if you have one:

```sh
docker compose -f docker/compose.yml -f docker/compose.override.yml --env-file .env up -d
```

The maintainer's machine remaps postgres → 9512, redis → 9510, api → 9514 and MinIO →
9500/9501. If you remap:

- Use `ports: !override` in the override; a plain list is appended to the base mappings.
- Set `FDI_S3_PUBLIC_ENDPOINT` to the new MinIO host port (it is signed into presigned
  download URLs).
- Point the frontend's `NEXT_PUBLIC_API_URL` at the new API port.
- Container-to-container traffic uses in-network names (`minio:9000`, `postgres:5432`)
  and is unaffected.

---

## 3. Compose files

### 3.1 `docker/compose.yml` (project `fdi`)

| Service | Image | Host ports | Role |
|---|---|---|---|
| `postgres` | `postgres:18.4` | 5432 | All application data (see [04](04-data-stores.md)) |
| `minio` | `ghcr.io/jaimin-ptl07/minio` (digest-pinned) | 9000, 9001 | Artifact store |
| `redis` | `redis:8.8.0` | 6379 | Celery result backend (nothing is stored there) |
| `rabbitmq` | `rabbitmq:4.3.2-management` | 5672, 15672 | Celery broker |
| `migrate` | backend image | — | One-shot: `alembic upgrade head && fdi-agent setup-checkpoints && fdi-agent seed-registry` |
| `api` | backend image | 8000 | FastAPI (`uvicorn fdi.main:app`) |
| `worker` | backend image | — | Celery, queue `celery` (stages, jobs) |
| `agent-worker` | backend image | — | Celery, queue `fdi.agent` (agent runs), node `agent@%h`, `mem_limit: 2g` |
| `outbox-relay` | backend image | — | `fdi-agent relay`: publishes outbox rows, re-dispatches lost work, purges old checkpoints and activity |
| `etcd` | `quay.io/coreos/etcd:v3.5.25` | — | Milvus metadata |
| `milvus` | `milvusdb/milvus:v2.6.20` | 19530 | Vector + BM25 index |
| `frontend` | `docker/frontend.Dockerfile` (`pnpm dev`) | 3000 | Next.js dev server, profile **`ui`** |

Notes:

- `frontend` is the only service with a profile in this file; `up` without
  `--profile ui` starts the backend only.
- `api`, `worker`, `agent-worker` and `outbox-relay` wait for `migrate` to succeed.
- Worker concurrency comes only from settings: `FDI_WORKER_CONCURRENCY` for `worker`, and
  the compose-only `FDI_AGENT_WORKER_CONCURRENCY` (default 2), mapped into the
  `agent-worker` container's `FDI_WORKER_CONCURRENCY`. There is deliberately no
  `--concurrency` flag. Workers are prefork.
- `x-backend-env` is the allowlist of environment variables passed to backend
  containers. Every Settings field must appear there, or setting it in `.env` has no
  effect. `FDI_CORS_ORIGINS` has an in-place default because an unset list-typed field
  would expand to `""` and fail JSON parsing at boot.
- `docker/rabbitmq.conf`: `deprecated_features.permit.transient_nonexcl_queues = true`
  is required (Celery's pidbox queues, used by the worker healthcheck);
  `consumer_timeout` is set but inert for classic queues.
- Volumes are bind mounts under `COMPOSE_DATA_ROOT` (`postgres`, `minio`, `redis`,
  `rabbitmq`, `etcd`, `milvus`).

### 3.2 Overlays and the production file

| File | Use |
|---|---|
| `docker/compose.laptop.yml` | Overlay for one person on one machine: one `worker` consumes both queues (`agent-worker` moves to profile `split-workers`), Milvus uses its built-in etcd and local storage in a new Docker-managed volume (`etcd` moves to profile `milvus-external-etcd`), memory limits on every service. After the first start run `fdi-mirror replay` once to fill the empty Milvus (not `fdi-retrieval reindex`, which sees cache hits and writes nothing). Details and measurements: `docs/operations/laptop-stack.md`. |
| `docker/compose.obs.yml` | Joins `api`, `worker`, `agent-worker`, `outbox-relay` to the external `fdi-obs-net` network of the Langfuse stack (§5). Use only while that stack is up. |
| `docker/compose.prod.yml` | Standalone production file, not an overlay. Caddy `edge` is the only service publishing ports (80/443); UI at `/`, API at `/api`. GHCR images (`IMAGE_TAG`, default `latest`), journald logging, `etcd`/`milvus` under profile `graph`. Requires `EDGE_DOMAIN`. Runbook: `docs/operations/deploy-day-runbook.md`. |

Typical commands from the repo root:

```sh
# Full dev stack with UI
docker compose -f docker/compose.yml --env-file .env --profile ui up -d

# Laptop overlay (add -f docker/compose.override.yml before it if you have one)
docker compose -f docker/compose.yml -f docker/compose.laptop.yml --env-file .env --profile ui up -d
docker compose -f docker/compose.yml -f docker/compose.laptop.yml --env-file .env exec api fdi-mirror replay

# With Langfuse running: add the obs overlay last
docker compose -f docker/compose.yml -f docker/compose.obs.yml --env-file .env up -d
```

### 3.3 Images

- `backend/Dockerfile`: two-stage `python:3.13-slim-trixie`, pinned uv, `uv sync
  --locked`, non-root `fdi` user, `CMD uvicorn fdi.main:app --host 0.0.0.0 --port 8000`.
  Build context is the repo root. Build arg `FDI_EMBED_MODEL` bakes the embedding
  weights.
- `docker/frontend.Dockerfile`: `node:24-slim`, `pnpm dev` (dev only).
- `docker/frontend.prod.Dockerfile`: multi-stage Next.js standalone build, `node
  server.js`.

---

## 4. Configuration (`.env.example`)

`.env.example` is the canonical list and documents each variable. The app reads
environment variables only; Compose reads `.env`. `FDI_` is reserved for Settings fields
(`backend/src/fdi/core/config.py`); Compose-only variables do not use it, except
`FDI_AGENT_WORKER_CONCURRENCY`, which only Compose reads.

**Required, no default** (boot fails without them): `FDI_DATABASE_URL`,
`FDI_BROKER_URL`, `FDI_RESULT_BACKEND`, `FDI_S3_ENDPOINT`, `FDI_S3_ACCESS_KEY`,
`FDI_S3_SECRET_KEY`, `FDI_AUTH_SECRET`. `.env.example` fills all but `FDI_AUTH_SECRET`
with dev values.

| Group | Variables |
|---|---|
| Compose only | `COMPOSE_DATA_ROOT`, `POSTGRES_*`, `MINIO_ROOT_*` (must equal `FDI_S3_ACCESS_KEY`/`SECRET_KEY`), `RABBITMQ_DEFAULT_*`, `EDGE_DOMAIN` and `IMAGE_TAG` (prod) |
| Stores & broker | `FDI_DATABASE_URL`, `FDI_BROKER_URL`, `FDI_RESULT_BACKEND`, `FDI_S3_ENDPOINT`, `FDI_S3_PUBLIC_ENDPOINT` (host-reachable, used only for presigning), `FDI_S3_PUBLIC_SECURE`, `FDI_S3_ACCESS_KEY`, `FDI_S3_SECRET_KEY`, `FDI_S3_BUCKET` (`artifacts`), `FDI_S3_SECURE` |
| Runtime | `FDI_WORKER_CONCURRENCY` (2), `FDI_LOG_LEVEL`, `FDI_ARTIFACT_URL_TTL_SECONDS` (3600), `FDI_MAX_UPLOAD_MB` (50), `FDI_CORS_ORIGINS` (JSON array, default `["http://localhost:3000"]`) |
| Azure DI | `FDI_AZURE_DI_ENDPOINT`, `FDI_AZURE_DI_KEY`, `FDI_AZURE_DI_MODEL`, `FDI_AZURE_DI_API_VERSION`, `FDI_AZURE_DI_POLLING_TIMEOUT_S` |
| Azure OpenAI | `FDI_GPT_ENDPOINT`, `FDI_GPT_KEY`, `FDI_GPT_DEPLOYMENT`, `FDI_GPT_MODEL`, `FDI_GPT_API_VERSION`. Deployment/model only seed new Operations' model configs and serve a registry outage; the live model is changed in the registry (`/prompts`) |
| Retrieval | `FDI_EMBED_MODEL`, `FDI_EMBED_DIM` (384), `FDI_MILVUS_URI` (unset ⇒ no vector index), `FDI_MILVUS_COLLECTION` (`fdi_chunks_v3`), `FDI_ENTITY_SIM_THRESHOLD` |
| Costing | `FDI_OCR_COST_PER_PAGE_INR`, `FDI_LLM_INPUT_COST_PER_MTOK_USD`, `FDI_LLM_OUTPUT_COST_PER_MTOK_USD`, `FDI_USD_TO_INR_RATE` |
| Schemas & eval | `FDI_EXTRACTION_SCHEMA_PATH` (the schema document the FOG loads; `/schema` edits it), `FDI_STANDARD_SCHEMA_PATH` (v4.3 system schema), `FDI_BENCHMARK_DIR`, `FDI_EXTRACTION_RUN_MAX_REPORTS` (10), `FDI_EXTRACTION_MAX_FIELDS_PER_CALL` (110), `FDI_EXTRACTION_FOLLOW_UP_ROUNDS` (2) |
| Auth | `FDI_AUTH_SECRET`, `FDI_AUTH_ACCESS_TTL_SECONDS` (900), `FDI_AUTH_REFRESH_TTL_SECONDS`, `FDI_AUTH_COOKIE_PATH` (`/auth` in dev, `/api/auth` behind the edge) |
| Limits | `FDI_RATE_LIMIT_*` (jobs/day 50, uploads/day 20, concurrent jobs 1, window, stale-job seconds), `FDI_DAILY_COST_CAP_INR` (500; 0 turns it off) |
| Agent runtime | `FDI_AGENT_*` budgets, lease and time limits, checkpoint and activity retention, `FDI_AGENT_EXTRACTION_APPROVAL_CELLS`, `FDI_OUTBOX_RELAY_INTERVAL_SECONDS` |
| Steps of Reports | `FDI_STEP_LIMIT_TOTAL` (2), `FDI_STEP_LEASE_SECONDS` (120), `FDI_STEP_RESEND_AFTER_SECONDS` (300), `FDI_STEP_TIME_LIMIT_OCR_SECONDS` / `_SEMANTIC_` / `_DEFAULT_` (1800 / 14400 / 3600), `FDI_STEP_ATTEMPTS_RATE_LIMITED` / `_UNAVAILABLE` / `_WORKER_LOST` / `_TIMED_OUT` / `_RESOURCE` / `_UNCERTAIN_CHARGE` / `_CODE_ERROR` (5 / 5 / 3 / 2 / 3 / 2 / 2), `FDI_STEP_ATTEMPTS_TOTAL` (8, of all kinds together), `FDI_STEP_RETRY_FIRST_WAIT_SECONDS` / `_LONGEST_` (30 / 900), `FDI_CIRCUIT_BREAKERS_ENABLED` (true), `FDI_CIRCUIT_BREAKER_FAILURES` (3), `FDI_CIRCUIT_BREAKER_LONG_WAIT_SECONDS` / `_FIRST_COOLDOWN_` / `_LONGEST_COOLDOWN_` / `_LONGEST_OUTAGE_` (60 / 30 / 600 / 86400), `FDI_REPAIR_CHECK_ENABLED`, `FDI_REPAIR_CHECK_INTERVAL_SECONDS` (300), `FDI_RELAY_STUCK_AFTER_SECONDS` (600) |
| Model-call policy | `FDI_MODEL_TIMEOUT_SECONDS`, `FDI_MODEL_MAX_ATTEMPTS`, `FDI_MODEL_BACKOFF_*`, `FDI_MODEL_RETRY_AFTER_MAX_SECONDS`, `FDI_AGENT_MAX_MODEL_RETRIES` |
| Observability | `FDI_SENTRY_DSN`, `FDI_TRACE_SAMPLE_RATIO`, `FDI_TRACE_CONTENT`, `FDI_LLM_TRACE_CONTENT`, `FDI_LLM_TRACE_CONTENT_MAX_CHARS`, `FDI_LANGFUSE_HOST`/`PUBLIC_KEY`/`SECRET_KEY`/`RETENTION_DAYS`/`UI_URL`, `FDI_ENV` (`local` or `prod`; `prod` refuses registry drafting), `FDI_RELEASE` |
| Alerts | `FDI_ALERT_*` thresholds (stuck runs, outbox backlog/age, error rate, daily spend, LLM failure/retry rate, zero-tool research, policy-replaced answers, cooldown) |

**Adding a Settings field** means updating three places, or it is inert or breaks boot:
`backend/src/fdi/core/config.py`, `x-backend-env` in `docker/compose.yml`, and
`.env.example`.

---

## 5. Observability stack (Langfuse, optional)

Self-hosted Langfuse v4 runs as its own compose project, `fdi-obs`
(`observability/compose.yml`, ADR-0024): `langfuse-web`, `langfuse-worker`,
`obs-postgres`, `obs-clickhouse`, `obs-minio`, `obs-redis`. Only the UI is published, on
`127.0.0.1:9516`. Full guide: `docs/operations/llm-observability.md`.

```sh
python scripts/obs_init_env.py --admin-email you@example.com   # writes observability/.env, prints 3 app settings
docker compose -f observability/compose.yml up -d
# copy FDI_LANGFUSE_HOST / _PUBLIC_KEY / _SECRET_KEY into .env, then:
docker compose -f docker/compose.yml -f docker/compose.obs.yml --env-file .env up -d
docker compose -f docker/compose.yml -f docker/compose.obs.yml --env-file .env exec api fdi-agent setup-langfuse
```

Open http://localhost:9516 and sign in with `LANGFUSE_ADMIN_PASSWORD` from
`observability/.env`. If you stop `fdi-obs`, start the app without `compose.obs.yml` (its
external network no longer exists). Sentry (`FDI_SENTRY_DSN`) is separate and optional.

---

## 6. First user and first Report

There is no sign-up. Create accounts with `fdi-admin` inside the `api` container:

```sh
docker compose -f docker/compose.yml --env-file .env exec api fdi-admin create-user --email you@example.com
docker compose -f docker/compose.yml --env-file .env exec api fdi-admin grant-admin --email you@example.com
```

Without `--password`, `create-user` generates a 24-character password and prints it once.
Other commands: `deactivate-user`, `activate-user`, `revoke-admin`, `list-users`. An
admin sees everyone's Audit events and the `/prompts` registry screen.

Then, with the `ui` profile up:

1. Open http://localhost:3000 and sign in at `/login`.
2. **Companies → Add company**: name, CIN (21 characters), sector.
3. On the Company page, **Upload report**: drop the annual-report PDF, check the Fiscal year
   and report type, upload. The upload (`POST /api/v1/companies/{id}/reports`) starts
   processing automatically; the drawer shows stage progress.
4. When processing finishes, open the Report from the Company's Reports tab, or ask about it in Research.

Processing needs the Azure credentials (OCR, classification, FOG mapping) and Milvus for
the vector index. Health checks: `GET /health` and `GET /ready`.

---

## 7. Tests

Backend tests live in `backend/tests/`: `unit/`, `integration/` (testcontainers; needs
Docker), `contract/{azure,bge,milvus}`, `e2e/`, and `harness/` (fault-injection harness
used by the failure matrix). Pytest markers:

| Marker | Needs |
|---|---|
| `integration` | Docker (testcontainers starts its own containers) |
| `e2e` | A running compose stack at `http://localhost:8000` and `FDI_E2E_EMAIL`/`FDI_E2E_PASSWORD`; skips itself otherwise |
| `azure` | Live Azure credentials |
| `milvus` | A live Milvus (`FDI_MILVUS_URI`) |
| `bge` | The real BGE model download; opt in with `FDI_RUN_BGE_TEST=1` |

```powershell
uv run --directory backend pytest tests/unit -q
uv run --directory backend pytest tests/integration -q     # Docker; takes a long time
```

Use `uv run --directory backend` (not `--project`) so tools pick up their config from
`backend/`. Frontend tests, including the mocked screenshot and axe script: see [06-frontend](06-frontend.md) §8.

---

## 8. Quality gates

```powershell
uv run --directory backend ruff check .
uv run --directory backend mypy --strict src
$env:PYTHONUTF8=1; uv run --directory backend lint-imports --config .importlinter
uv run --directory backend pytest tests/unit -q
uv run --directory backend pytest tests/integration -q

cd frontend
pnpm lint; pnpm typecheck; pnpm check:api; pnpm exec vitest run; pnpm build
```

- ruff: line length 100, `py313`, rules `E,F,I,UP,B,ASYNC,C4,SIM`.
- mypy: strict, with the pydantic plugin.
- `lint-imports`: 33 contracts in `backend/.importlinter` enforcing the modular-monolith
  layering (ADR-0027, `docs/architecture/modular-monolith.md`). On Windows run it
  unredirected and with `PYTHONUTF8=1`: when its output cannot be encoded it exits 1,
  which looks like a broken contract.
- After changing `/api/v1` shapes, regenerate the OpenAPI snapshot from `backend/`
  (`python -m fdi.api.openapi > ../frontend/lib/api/v1-openapi.json`), then
  `pnpm gen:api` in `frontend/`.
- After changing models, add a migration; `alembic check` must report no drift.

---

## 9. CI (`.github/workflows/ci.yml`)

Runs on pushes to `main` and on every pull request.

| Job | Steps |
|---|---|
| `backend` | `uv sync --locked`; ruff; `mypy --strict src`; lint-imports; unit tests; **migration drift** (`alembic upgrade head` then `alembic check` against a Postgres service container); GHCR login; integration tests (testcontainers, using the private MinIO mirror — the package must grant this repository Actions access) |
| `frontend` | Node 24, corepack, `pnpm install --frozen-lockfile`, lint, typecheck, `check:api`, `vitest run`, build |
| `compose` | Renders the dev, laptop and production compose files with `.env.example`; checks that in production only `edge` publishes ports and every service logs to journald |
| `images` | `main` pushes only, after the three jobs pass: builds backend and frontend images for linux/amd64 and linux/arm64, pushes to `ghcr.io/jaimin-ptl07/fdi-backend` and `fdi-frontend`, and creates multi-arch manifests tagged `sha-<short>` and `latest` |

Not in CI: backend `e2e`, Playwright, live Azure suites, the failure matrix, the answer
benchmarks and the load test. These are release checks (ADR-0015,
`docs/operations/release-checklist.md`).

---

## 10. Operations reference

### 10.1 Console scripts (run in the `api` container, e.g. `... exec api fdi-agent health`)

| Command | Subcommands |
|---|---|
| `fdi-admin` | `create-user`, `grant-admin`, `revoke-admin`, `deactivate-user`, `activate-user`, `list-users` |
| `fdi-agent` | `setup-checkpoints`, `seed-registry`, `registry-export`, `registry-import`, `relay`, `purge-checkpoints`, `purge-activity`, `fail-run`, `health`, `costs`, `setup-langfuse`, `purge-langfuse` |
| `fdi-mirror` | `check`, `replay` (rebuild Milvus from stored artifacts) |
| `fdi-retrieval` | `reindex` (into the v3 collection) |
| `fdi-graph` | `backfill [--dry-run] [--force]` (structure graph into Postgres) |
| `fdi-facts` | `seed-concepts`, `project`, `backfill`, `export`, `rebuild --yes` |
| `fdi-companies` | `backfill` |
| `fdi-schemas` | `import-standard` |
| `fdi-audit` | `backfill` |

### 10.2 `scripts/` (repo root)

| Script | Purpose |
|---|---|
| `score_pipeline.py` | Score an extraction record, `fog_reason` artifact (`--reasoning`) or stored facts (`--facts`) against `docs/groundtruth/`. A measurement, never a gate |
| `eval_answers.py` | `/ask` benchmark: `generate`, `run`, `diff` (v0 baseline in `docs/groundtruth/benchmark/v0/baseline/`; adversarial set in `docs/groundtruth/benchmark/adversarial`; tool-routing set in `docs/groundtruth/benchmark/tool-routing`, see `docs/groundtruth/README.md`) |
| `eval_user_scenarios.py` | Layer 7 user simulation through the Conversations API (`validate`, `dry-run`, run) over `docs/groundtruth/benchmark/user-simulation/` |
| `failure_matrix.py` | Fault-injection scenarios from `backend/tests/harness`; `run` and `report` (needs Docker, no Azure) |
| `agent_load_test.py` | Concurrent agent runs against a live stack: latency, ingestion delay, queue depth |
| `obs_init_env.py` | Generate `observability/.env` for the Langfuse stack |
| `dump_taxonomy_grid.py`, `build_taxonomy_schema.py`, `build_reasoned_schema.py`, `merge_v4_3_schema.py` | Build the v4.3 field schema from the taxonomy workbook |
| `gt_template.py`, `harvest_aliases.py` | Ground-truth skeletons; alias suggestions for human review |

Python scripts run through the backend environment, e.g.
`uv run --directory backend python ../scripts/eval_answers.py ...`.

### 10.3 Runbooks in `docs/operations/`

- `laptop-stack.md` — the laptop overlay, memory measurements, WSL2 `.wslconfig`.
- `llm-observability.md` — Langfuse setup, dashboards, retention, registry flow (draft →
  eval → approve), promotion with `registry-export`/`registry-import`, rollback.
- `release-checklist.md` — checks required before deploying agent changes.
- `deploy-day-runbook.md` — standing up `compose.prod.yml` on a VM.
- `failure-matrix/` — recorded failure-matrix reports.

---

## 11. Known caveats

- **MinIO is knowingly unpatched** for CVE-2025-62506 (ADR-0001). The accepted risk
  assumes no published ports; the dev and laptop compose files publish 9000/9001, so never
  run them on a reachable host.
- **MinIO image is private** on GHCR: a fresh host or CI job needs registry access.
- **`FDI_MILVUS_URI` unset** ⇒ the `index` stage records a skip and vector retrieval
  degrades; the API still starts. Leave it unset when Milvus is not deployed.
- **Milvus down** ⇒ the API still starts, search routes answer 503 and recover by
  themselves, and the `index` stage and Report deletes fail until it is back: reprocess
  from `index`, or delete again. An old collection without the v3
  `basis`/`kind` fields is refused; use a new `FDI_MILVUS_COLLECTION` and
  `fdi-retrieval reindex`.
- **Laptop overlay starts with an empty Milvus**; run `fdi-mirror replay` once.
- **RabbitMQ `consumer_timeout` is inert** with classic queues.
- **Celery reads Settings lazily**, on first access to `app.conf`, so importing the
  worker app does not need a full environment; the worker still fails at boot on bad
  settings.
- **Backend rules that tests and import-linter rely on**: `domain/` and `shared/` stay
  pure; no `async def` under `@app.task`; no event loop, engine or pool created at
  import; bind the correlation id before `asyncio.run()`; prefork workers only.
- **Windows**: many repo files are CRLF; scripts that match `\n` against `\r\n` silently
  match nothing.
