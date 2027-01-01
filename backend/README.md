# backend

The Python backend for Financial Document Intelligence (package `fdi`, Python 3.13). It contains:
- the FastAPI API;
- the Celery workers that run the ingestion pipeline, jobs and agents;
- the console scripts (`fdi-*`);
- the Alembic migrations.

Source lives under `src/fdi`. Tests live under `tests/`, in `unit`, `integration`, `contract/{azure,bge,milvus}`, `e2e` and `harness`.

For what the product does and how to run the whole stack, start at the [root README](../README.md). The code-level reference is [`docs/technical/03-backend.md`](../docs/technical/03-backend.md).

## Architecture

The backend is a modular monolith packaged by business module (ADR-0027). Read [`docs/architecture/modular-monolith.md`](../docs/architecture/modular-monolith.md) for:
- the tree and the import rules;
- where each capability lives;
- how to add a module, route, stage or CLI;
- the agentic research flow, traced file by file.

Code that moved in the restructure is mapped from old path to new in [`modular-monolith-path-map.md`](../docs/architecture/modular-monolith-path-map.md).

```
src/fdi/
├── main.py, lifespan.py   the FastAPI app and its composition root
├── cli/                   console-script roots
├── api/                   route registration (router.py), app-level routers, offline OpenAPI (openapi.py)
├── workers/               Celery app (configured lazily on first conf read), tasks, composition
├── modules/               13 business modules, lowest first:
│                          identity → audit → llmops → usage → jobs → documents →
│                          companies → facts → retrieval → extraction → agents →
│                          research → evaluation
│                          (each: domain/, service(s), repositories, models, schemas, router(s), cli, …)
├── infrastructure/        shared adapters: db, storage (MinIO/S3), broker, llm, ocr (Azure DI), embeddings (BGE)
├── observability/         tracing, Sentry, Langfuse, correlation ids
├── core/                  config (Settings), logging, security
└── shared/                tiny pure kernel
```

- **Import direction:** a module imports only modules below it, and only through `fdi.modules.<m>` or `fdi.modules.<m>.domain`.
- **Pure code:** every `domain/` package, and `fdi.shared`, are pure (no I/O, config, clock or randomness).
- **Enforcement:** `lint-imports` (`.importlinter`) enforces both rules with 33 contracts.

| Module | Owns |
|---|---|
| `identity` | Invitee accounts, login, the JWT access token plus rotating refresh cookie, the admin flag |
| `audit` | the append-only Audit log (`audit_event`), written in the same transaction as the change |
| `llmops` | the prompt and model registry: drafts, eval gate, admin approval, rollback, pricing |
| `usage` | the daily spend cap, rate limits, cost attribution |
| `jobs` | API jobs, the transactional outbox, dispatch, leases, per-Invitee limits |
| `documents` | Report intake (checksum, dedup, versions), the stage framework (`pipeline/`), the document-level stages |
| `companies` | the Company registry (by CIN), name resolution (including near-miss suggestions), Filings, Workspaces, the issuer stage |
| `facts` | the Financial Object Graph stages, the Concept taxonomy, Observations and Financial facts, Metrics, comparison |
| `retrieval` | unified retrieval that returns Evidence: Milvus dense + BM25, the Postgres structure graph, the chunk/embedding/index stages |
| `extraction` | Extraction schemas (system, user, fork), the extractor, Extraction runs, value review, XLSX export |
| `agents` | the agent runtime (LangGraph inside Celery, checkpoints, run events), the tool registry, Claims, the answer policy |
| `research` | the supervisor graph and specialists, `/ask`, Conversations, Research sessions and reports |
| `evaluation` | benchmarks, scoring, the LLM judge, Layer 7 scenarios, registry draft evals |

## Processes

| Process | Command (in `docker/compose.yml`) | Does |
|---|---|---|
| `migrate` | `alembic upgrade head && fdi-agent setup-checkpoints && fdi-agent seed-registry` | one-shot schema, checkpoint and registry setup (Alembic head `0039`) |
| `api` | `uvicorn fdi.main:app` (image default) | HTTP API on :8000 |
| `worker` | celery `-Q celery` | ingestion stages (`fdi.run_step`), jobs (`fdi.run_job`), fact projection (`fdi.project_facts`) |
| `agent-worker` | celery `-Q fdi.agent` | agent runs (`fdi.run_agent`) |
| `outbox-relay` | `fdi-agent relay` | publishes queued requests the API's fast path missed and sweeps stale leases |

All workers are prefork with `acks_late` and prefetch 1. Concurrency comes from `FDI_WORKER_CONCURRENCY` and `FDI_AGENT_WORKER_CONCURRENCY`.

## Console scripts

| Script | Subcommands |
|---|---|
| `fdi-admin` | `create-user`, `grant-admin`, `revoke-admin`, `deactivate-user`, `activate-user`, `list-users`. This is the only way to create accounts. |
| `fdi-agent` | **deploy:** `setup-checkpoints`, `seed-registry`<br>**registry promotion:** `registry-export`, `registry-import`<br>**runtime:** `relay`, `fail-run`<br>**retention:** `purge-checkpoints`, `purge-activity`<br>**monitoring:** `health` (alert checks), `costs`<br>**Langfuse:** `setup-langfuse`, `purge-langfuse` |
| `fdi-mirror` | `check` (every stage artifact present), `replay` (rebuild Milvus from stored artifacts) |
| `fdi-facts` | `seed-concepts`, `project`, `backfill`, `export`, `rebuild --yes` |
| `fdi-graph` | `backfill [--dry-run] [--force]`: reload structure graphs into Postgres |
| `fdi-retrieval` | `reindex`: rewrite every Report's vectors into the current collection |
| `fdi-schemas` | `import-standard`: publish the standard Extraction schema |
| `fdi-companies` | `backfill`: file already-ingested Reports under their Companies, or queue their issuer stage |
| `fdi-audit` | `backfill`: a one-time copy of older change history into the Audit log |

Run them inside the stack with `docker compose -f docker/compose.yml --env-file .env exec api <script> …`.

## Setup

```powershell
uv sync --project backend
```

Settings come from `FDI_*` environment variables (`src/fdi/core/config.py`; see `.env.example`). Unknown `FDI_` variables are rejected. Seven variables have no default:
- `FDI_DATABASE_URL`
- `FDI_BROKER_URL`
- `FDI_RESULT_BACKEND`
- `FDI_S3_ENDPOINT`
- `FDI_S3_ACCESS_KEY`
- `FDI_S3_SECRET_KEY`
- `FDI_AUTH_SECRET`

## OpenAPI

The running API serves no `/openapi.json`, Swagger or ReDoc: an anonymous route inventory is exactly what the auth gate exists to prevent. The `/api/v1` document is built offline and committed beside the frontend's generated types:

```powershell
cd backend
uv run python -m fdi.api.openapi > ../frontend/lib/api/v1-openapi.json
cd ../frontend; pnpm gen:api
```

Two tests keep them in sync:
- `tests/unit/test_v1_openapi_snapshot.py` fails when the committed snapshot is stale.
- The frontend's `pnpm check:api` fails when the generated types are stale.

## Quality gates

Run from the repo root:

```powershell
uv run --directory backend ruff check .
uv run --directory backend mypy --strict src
$env:PYTHONUTF8=1; uv run --directory backend lint-imports --config .importlinter
uv run --directory backend pytest tests/unit -q
uv run --directory backend pytest tests/integration -q   # testcontainers; needs Docker
```

- **`lint-imports`:** run it with stdout going to the console. On Windows, under a cp1252 redirect, it exits 1 even when every contract is kept; `PYTHONUTF8=1` avoids that.
- **Behaviour freeze:** `tests/unit/architecture/` pins the route table, the OpenAPI document, ORM metadata, Celery tasks and console scripts in snapshot files. Refresh a snapshot with `FDI_FREEZE_UPDATE=1` only when a change is intended, and review its diff.
- **Migration drift:** CI runs `alembic upgrade head && alembic check` against an empty Postgres. Models and migrations must agree.

### Test markers

| Marker | Runs when | Needs |
|---|---|---|
| `integration` | always in CI | Docker (testcontainers starts Postgres, MinIO, RabbitMQ and Redis) |
| `e2e` | `FDI_E2E_EMAIL` and `FDI_E2E_PASSWORD` set | the stack running on `localhost:8000` |
| `azure` | live Azure credentials set | real Azure calls |
| `milvus` | `FDI_MILVUS_URI` set | a reachable Milvus; each test uses a throwaway collection |
| `bge` | `FDI_RUN_BGE_TEST=1` | the real embedding model |

For the fast inner loop, deselect the container and stack tests:

```powershell
uv run --directory backend pytest -m "not integration and not e2e" -q
```

That form touches no network and shows no misleading "skipped" e2e lines: the reachability probe lives in a fixture, so deselecting `e2e` never opens a socket.

### Why `--directory` and not `--project`

`--project` picks the venv but leaves the working directory alone, and pytest and mypy discover their config from the filesystem rather than from uv. So, run from the repo root, `--project` silently discards everything in `pyproject.toml`:
- **pytest:** its rootdir is misdetected and `asyncio_mode` falls back to `STRICT`, so every unmarked `async def` test fails with "async def functions are not natively supported".
- **mypy:** it never loads `[tool.mypy]` at all (its config search is cwd-only), so `ignore_missing_imports` and `strict` are both dead.

`--directory` sets the cwd, so every tool finds the config. Don't "simplify" it back.
