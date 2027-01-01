# 02 · Technology Stack — Every Tool, With Versions and Rationale

> Part of the FDI technical documentation set ([index](README.md)). Regenerated
> 2026-12-12 from `main` (94a1104). "Constraint" is what the manifest declares
> (`backend/pyproject.toml`, `frontend/package.json`); "locked" is what the lockfile
> resolves today (`backend/uv.lock`, `frontend/pnpm-lock.yaml`). Image tags are from
> `docker/compose*.yml` and `observability/compose.yml`. Re-check them when the lockfiles
> or compose files change.

---

## 1. Languages & runtimes

| Language / runtime | Version | Where |
|---|---|---|
| Python | **3.13** (`>=3.13,<3.14`), CPython via uv; image base `python:3.13-slim-trixie` | `backend/` |
| TypeScript | 5.9.3 (constraint `^5`), `strict` | `frontend/` |
| Node.js | **24** (`node:24-slim` images, CI `setup-node` 24) | `frontend/`, `docker/frontend*.Dockerfile` |
| SQL | PostgreSQL 18.4 dialect | Alembic migrations (`backend/alembic/`), head `0039_structure_graph` |

## 2. Backend — runtime dependencies (`backend/pyproject.toml`)

| Package | Constraint | Locked | Purpose |
|---|---|---|---|
| `fastapi` | ≥0.139 | 0.139.0 | HTTP API ([05-api.md](05-api.md)). Swagger/ReDoc/`openapi.json` are not served; `/api/v1` OpenAPI is generated offline by `python -m fdi.api.openapi` |
| `uvicorn[standard]` | ≥0.35 | 0.51.0 | ASGI server (image `CMD uvicorn fdi.main:app`) |
| `pydantic` / `pydantic-settings` | ≥2.13 / ≥2.14 | 2.13.4 / 2.14.2 | Request/response models; env `Settings` (`fdi/core/config.py`, rejects unknown `FDI_*` vars) |
| `sqlalchemy[asyncio]` | ≥2.0.51 | 2.0.51 | ORM, async engine (built inside each task's coroutine, never at import) |
| `asyncpg` | ≥0.31 | 0.31.0 | Postgres driver for all application data (`postgresql+asyncpg://`) |
| `alembic` | ≥1.18 | 1.18.5 | Migrations; run by the one-shot `migrate` service; CI runs `alembic check` for model/migration drift |
| `celery` | ≥5.6.3 | 5.6.3 | Stages, jobs and Agent runs; **prefork pool only**, queues `celery` and `fdi.agent` |
| `kombu` | ≥5.6.2 | 5.6.2 | Declared explicitly because `fdi.infrastructure.broker.health` imports it (the API's `/ready` probes the broker without importing `fdi.workers`) |
| `redis` | ≥5.2 | 8.0.1 | Celery result backend client (tasks ignore their results) |
| `minio` | ≥7.2.20 | 7.2.20 | S3-compatible artifact store client |
| `structlog` | ≥26.1 | 26.1.0 | Structured logging with correlation ids |
| `python-multipart` | ≥0.0.32 | 0.0.32 | Multipart PDF upload parsing |
| `azure-ai-documentintelligence` | ≥1.0.2 | 1.0.2 | **OCR** — `prebuilt-layout`, API `2024-11-30`, 600 s poll timeout |
| `openai` | ≥2.46.0 | 2.46.0 | **Azure OpenAI** — section classification, FOG mapping residue, field extraction, agent turns, verification, synthesis, eval judge; temperature 0 by default |
| `pymilvus` | ≥2.6 | **3.0.0** | Milvus client (dense + BM25). Note the lock resolves a 3.x client against a 2.6 server. Importing it loads the repo-root `.env` into `os.environ` (python-dotenv side effect) |
| `fastembed` | ≥0.8.0 | 0.8.0 | **Local embeddings** — `BAAI/bge-small-en-v1.5`, ONNX on CPU, 384-dim, ~130 MB one-time model download |
| `langgraph` | **==1.2.24** | 1.2.24 | Agent graphs (supervisor, `ask`, `research_report`) run inside Celery tasks (ADR-0008) |
| `langgraph-checkpoint` / `langgraph-checkpoint-postgres` | **==4.3.2 / ==3.2.1** | same | Postgres checkpointer in schema `langgraph` (ADR-0009). Pinned exactly: resume semantics depend on the checkpoint layout |
| `psycopg[binary]` / `psycopg-pool` | **==3.3.9 / ==3.3.3** | same | The checkpointer's driver only; application data stays on asyncpg |
| `pyjwt` | ≥2.10 | 2.15.1 | Access tokens (app-level JWT gate, ADR-0002) |
| `argon2-cffi` | ≥25.1 | 25.1.0 | argon2id password hashes |
| `sentry-sdk` | ≥2.19 | 2.71.0 | Errors and traces (optional, `FDI_SENTRY_DSN`; content-free, ADR-0015/0024) |
| `opentelemetry-api` / `-sdk` | ≥1.30 | 1.45.2 (sdk) | Tracing API; spans go to Sentry and, filtered, to Langfuse |
| `opentelemetry-instrumentation-{fastapi,celery,sqlalchemy,asyncpg,psycopg,httpx}` | ≥0.66b2 | — | Auto-instrumentation |
| `opentelemetry-exporter-otlp-proto-http` | ≥1.30 | — | OTLP/HTTP export to Langfuse (`fdi/observability/langfuse.py`). There is **no** Langfuse Python SDK dependency |
| `xlsxwriter` | ≥3.2 | 3.3.4 | XLSX export of Extraction runs |

There is **no** Neo4j driver: the structure graph moved to Postgres (ADR-0026, #135).

Dev group (locked): `pytest` 9.1.1 · `pytest-asyncio` 1.4.0 (`asyncio_mode = "auto"`) ·
`httpx` 0.28.1 · `ruff` 0.15.21 · `mypy` 2.3.0 (**strict**, pydantic plugin) ·
`import-linter` 2.13 · `testcontainers[postgres,minio,rabbitmq,redis]` **==4.14.2** (exact
pin; integration tests start their own containers).

pytest markers: `integration`, `e2e`, `azure`, `milvus`, `bge`.

Build: hatchling, wheel packages `src/fdi`. `uv.lock` is committed; uv is pinned to
**0.11.28** in CI (`astral-sh/setup-uv@v5`) and in `backend/Dockerfile`.

Console scripts (`[project.scripts]`): `fdi-admin`, `fdi-mirror`, `fdi-companies`,
`fdi-schemas`, `fdi-retrieval`, `fdi-facts`, `fdi-graph`, `fdi-agent`, `fdi-audit`.

## 3. Frontend — dependencies (`frontend/package.json`, pnpm 9.15.9)

| Package | Constraint | Locked | Purpose |
|---|---|---|---|
| `next` | 16.2.10 (pinned) | 16.2.10 | App Router framework; `output: standalone` image for prod |
| `react` / `react-dom` | 19.2.4 (pinned) | 19.2.4 | UI runtime |
| `@tanstack/react-query` | ^5 | 5.101.3 | All server state: caching, polling, mutations |
| `pdfjs-dist` | ^4 | 4.10.38 | PDF rendering + provenance overlay coordinate space |
| `radix-ui` | ^1.8.4 | 1.8.4 | Unstyled menus, popovers and tooltips: focus management, typeahead, arrow keys (ADR-0028) |
| `cmdk` | ^1.1.1 | 1.1.1 | Command palette and combobox (ADR-0028) |
| `lucide-react` | ^1.90.0 | 1.90.0 | Icons (ADR-0028) |
| `tailwind-merge` | ^3.7.3 | 3.7.3 | Lets a later utility class win over an earlier one of the same kind (`components/ui/cn.ts`) |
| `clsx` | ^2 | 2.1.1 | Joins conditional class names, with `tailwind-merge`, in `components/ui/cn.ts` |

devDependencies (locked): `tailwindcss` + `@tailwindcss/postcss` 4.3.3 · `typescript`
5.9.3 · `eslint` 9.39.5 + `eslint-config-next` 16.2.10 (flat config) · `vitest` 3.2.7 +
`@vitejs/plugin-react` 5.2.0 · `@testing-library/react` 16.3.2 / `jest-dom` 6.9.1 /
`user-event` 14.6.1 · `msw` 2.15.0 · `jsdom` 26.1.0 · `openapi-typescript` 7.13.0 (pinned;
`pnpm gen:api` generates `lib/api/v1.d.ts` from the committed `lib/api/v1-openapi.json`,
`pnpm check:api` checks drift) · `@playwright/test` 1.65.1 (pinned; opt-in `pnpm e2e`
against a live stack, not in CI) · `@types/node` ^20 / `@types/react` ^19 /
`@types/react-dom` ^19.

pnpm 9.15.9 comes from `packageManager` via corepack. `frontend/package-lock.json` is a
stray file; `pnpm-lock.yaml` is the lockfile.

## 4. Data stores & brokers (`docker/compose.yml`)

| Store | Image | Role |
|---|---|---|
| PostgreSQL | `postgres:18.4` | All relational data: documents and stage runs, Companies, Financial facts, Extraction schemas/runs, Agent runs/events/tool calls, Conversations, Research sessions, audit events, usage ledger, LLM registry, the structure graph (`graph_node`/`graph_edge`), and the LangGraph checkpoints (schema `langgraph`) |
| MinIO | `ghcr.io/jaimin-ptl07/minio:RELEASE.2025-09-07T16-13-09Z@sha256:…` (private GHCR mirror, digest-pinned) | Artifact store (S3 API): PDFs and every stage artifact. Knowingly unpatched CVE-2025-62506 (ADR-0001); never expose the dev compose. Pulling it needs `docker login ghcr.io` |
| RabbitMQ | `rabbitmq:4.3.2-management` | Celery broker (classic queues) |
| Redis | `redis:8.8.0` | Celery result backend (nothing is stored there) |
| Milvus | `milvusdb/milvus:v2.6.20` + `quay.io/coreos/etcd:v3.5.25` | Hybrid retrieval: 384-dim dense + BM25 sparse in one collection (`fdi_chunks_v3` by default, `FDI_MILVUS_COLLECTION`) |

In `docker/compose.prod.yml` the edge is `caddy:2.10.2` (the only service with published
ports, 80/443); backend and frontend images come from
`ghcr.io/jaimin-ptl07/fdi-backend` / `fdi-frontend`; etcd and Milvus sit behind
`--profile graph`; logging is journald.

## 5. LLM observability stack (`observability/compose.yml`, compose project `fdi-obs`)

| Service | Image | Role |
|---|---|---|
| `langfuse-web` / `langfuse-worker` | `docker.langfuse.com/langfuse/langfuse(-worker)` tag `4.91.0` (`LANGFUSE_IMAGE_TAG`) | Self-hosted Langfuse v4; UI on `127.0.0.1:9516` only |
| `obs-clickhouse` | `clickhouse/clickhouse-server:26.3.62.3` | Langfuse trace storage |
| `obs-postgres` | `postgres:17.12` (digest-pinned) | Langfuse metadata |
| `obs-redis` | `redis:7.4.12` (digest-pinned) | Langfuse queue |
| `obs-minio` | `cgr.dev/chainguard/minio` (digest-pinned) | Langfuse event/media blobs |

The app joins it through `docker/compose.obs.yml` (network `fdi-obs-net`). Setup is in
`docs/operations/llm-observability.md`.

## 6. External cloud services

| Service | Use | Config | When unset |
|---|---|---|---|
| **Azure Document Intelligence** | OCR & layout (`prebuilt-layout`, API `2024-11-30`) | `FDI_AZURE_DI_ENDPOINT`, `FDI_AZURE_DI_KEY` | The stack boots; the `ocr` stage cannot run |
| **Azure OpenAI** | `semantic`, `fog_mapping`, Extraction, every agent operation, eval judge | `FDI_GPT_ENDPOINT`, `FDI_GPT_KEY`, `FDI_GPT_DEPLOYMENT` (default `gpt-4o`), API version `2024-10-21` | Model-backed work fails or degrades; deterministic stages still run |
| Embeddings | **local** BGE-small via fastembed (replaced Azure embeddings at SP-13b) | `FDI_EMBED_MODEL`, `FDI_EMBED_DIM` | n/a — no credentials |
| Sentry | Errors and OTel traces, content-free | `FDI_SENTRY_DSN` | Disabled |

Which Azure deployment, model family, temperature and per-token prices each of the 14
operations uses is a versioned **Model config** in the LLM registry (ADR-0025);
`FDI_GPT_*` only seed new operations and serve as an outage fallback. Every model call
goes through one policy (`fdi/infrastructure/llm/model_policy.py`: timeout, retries,
backoff, Retry-After, budget).

Credentials live only in `.env` (gitignored); `.env.example` carries placeholders.

## 7. Infrastructure & tooling

| Tool | Version/pin | Purpose |
|---|---|---|
| Docker Compose | project `fdi`; `docker/compose.yml` + optional `compose.laptop.yml`, `compose.obs.yml`; separate `compose.prod.yml` | The whole stack. `--env-file .env` is required with `-f docker/compose.yml`. Migrations run at boot via the one-shot `migrate` service (`alembic upgrade head && fdi-agent setup-checkpoints && fdi-agent seed-registry`). The UI is behind `--profile ui` |
| uv | 0.11.28 (pinned) | Python env/lock runner — `uv run --directory backend …` |
| pnpm | 9.15.9 (packageManager + corepack) | Frontend installs (`--frozen-lockfile`) |
| ruff | 0.15.21 locked (≥0.8) | Lint: line 100, py313, rules `E,F,I,UP,B,ASYNC,C4,SIM` |
| mypy | 2.3.0 locked (≥1.13), **strict** | Type gate (pydantic plugin) |
| import-linter | 2.13 | 33 contracts in `backend/.importlinter`: entrypoint layers, layers inside each module, domain purity, module order, per-module public API (ADR-0027). Run unredirected on Windows |
| pytest | 9.1.1 locked (≥8.3) | Unit (default, incl. architecture snapshot tests), integration (testcontainers), contract (`azure`/`bge`/`milvus`), e2e (live stack) |
| vitest / Playwright | 3.2.7 / 1.65.1 | Frontend unit tests beside the source; opt-in E2E in `frontend/e2e/` |
| GitHub Actions | `.github/workflows/ci.yml`: `setup-uv@v5`, `setup-node@v4`, `docker/build-push-action@v6` | Jobs: backend (ruff, mypy, lint-imports, unit, migration drift, integration), frontend (lint, typecheck, check:api, vitest, build), compose (renders dev/laptop/prod), images (on `main`: amd64 + arm64 backend/frontend to GHCR) |

## 8. Why these choices (recorded rationale)

- **Azure DI for OCR** settled the OCR-engine question (2026-07-17). The OCR artifact keeps
  a stable subset of its output so an Azure schema change is absorbed in one normalizer.
- **BGE-small local embeddings** replaced Azure OpenAI embeddings at SP-13b: free,
  credential-free, CPU-only, 384 dims.
- **Milvus 2.6** ships dense and **BM25 sparse** in one collection via its `Function`
  feature. The BM25 analyzer must exist at collection creation, hence versioned collection
  names (`fdi_chunks_v3` now; `fdi-retrieval reindex` rebuilds into it).
- **Postgres for the structure graph** (ADR-0026): the graph is a two-level tree per Report
  read with one-hop queries; two tables replaced Neo4j, removed a service and ~0.9 GB of
  RAM, and made the graph transactional with its document. A graph engine returns only
  for a concrete multi-hop need.
- **LangGraph inside Celery** (ADR-0008) with a **Postgres checkpointer in its own schema**
  (ADR-0009): Agent runs reuse the existing worker, queue and retry machinery, and a
  redelivered run resumes at its last checkpoint. Versions are pinned exactly for that
  reason.
- **Transactional outbox** (ADR-0010): a run is enqueued in the same transaction that
  creates it; `fdi-agent relay` publishes anything the API could not.
- **Celery prefork only** — stages are CPU-bound; gevent/eventlet starve the broker
  heartbeat and cannot enforce time limits on blocking tasks. Ingestion runs on the
  default `celery` queue and Agent runs on `fdi.agent`, so research never starves
  ingestion. The steps of Reports can have two queues of their own, `fdi.azure` and
  `fdi.steps` (`FDI_SPLIT_LANES`, off; ADR-0031). Agent-driven extraction and Research-report generation stay on `fdi.agent`
  rather than getting their own queues until a load test (`scripts/agent_load_test.py`)
  shows they must not (ADR-0016).
- **Content-addressed MinIO artifacts** make incremental reprocessing a property of the
  framework: a stage can change and regenerate only its downstream without re-paying for
  OCR. MinIO runs from an archived release mirrored to GHCR with a known CVE accepted for
  local use (ADR-0001).
- **App-level JWT gate** (ADR-0002) with argon2id and a rotating httpOnly refresh cookie:
  the Gated demo protects operating cost, not user data; no self-signup.
- **Self-hosted Langfuse via plain OTLP** (ADR-0024): model prompts and replies go only to
  a stack FDI controls; Sentry stays content-free. Using OpenTelemetry as the only
  instrumentation API means no vendor SDK in the code.
- **Prompts and models versioned in FDI** (ADR-0025): a Draft goes Live only through an
  eval gate (no per-kind drop, no item regression) and admin approval; prod imports
  approved versions from local (`fdi-agent registry-export` / `registry-import`).
- **fastembed directly** keeps embedding local and the `Stage` seam mockable (a fake
  embedding client in the default suite; no billed call in unit tests).
- **Next.js**: the dev compose runs the dev server (`pnpm dev`, `docker/frontend.Dockerfile`);
  production uses a standalone build (`docker/frontend.prod.Dockerfile`, `node server.js`)
  behind Caddy with the API same-origin at `/api`.
- **Tokens, Tailwind and borrowed behaviour, no component kit** (ADR-0028): primitives
  are written in `frontend/components/ui/` with Tailwind utilities that can only name a
  design token; Radix and cmdk supply keyboard and focus behaviour only. A styled kit or
  shadcn's generator was rejected because it brings its own tokens and stock palette.
