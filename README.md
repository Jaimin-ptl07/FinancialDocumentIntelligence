# Financial Document Intelligence (FDI)

FDI turns the annual reports of Indian listed companies into figures you can trace back to the page they came from.

You upload annual-report PDFs into a **Company**. FDI then:
- reads each **Report** (OCR, structure, tables, notes, standalone vs consolidated);
- builds **Financial facts** with provenance from it;
- answers research questions with an agent that cites its sources and states only figures it has verified.

The Python backend is a modular monolith (FastAPI, Celery, LangGraph). The frontend is Next.js. Postgres, MinIO, RabbitMQ, Redis and Milvus run under Docker Compose. OCR uses Azure Document Intelligence and the language models are Azure OpenAI. Embeddings run locally (BGE-small).

> **Status (2026-12):** the ingestion pipeline, Financial facts, agentic research, Extraction schemas and runs, Audit log and LLMOps (tracing, plus a prompt and model registry) are all built and in use. See [Project history](#project-history) for how it got here, and [`docs/README.md`](docs/README.md) for every design document.

---

## What it does

| Area | What you get | Where |
|---|---|---|
| **Companies & Filings** | A Company is identified by its CIN (ADR-0003). Upload several years of annual reports into it; each Report is checked against the CIN printed inside it (ADR-0020). | `/companies` |
| **Ingestion** | Uploading starts a 23-stage Celery pipeline:<br>• Azure DI OCR<br>• structure repair (headers and footers removed, tables stitched across pages)<br>• document AST and structure graph<br>• standalone/consolidated basis detection<br>• chunks with local BGE-small embeddings, indexed in Milvus (dense + BM25)<br>• the Financial Object Graph | automatic |
| **Financial facts** | A taxonomy of 578 Concepts, with a fact for each Concept × Fiscal year × basis. Every fact links to its page. Restatements and disagreements between sources are flagged. 13 deterministic Metrics (margins, growth, ROE, debt/equity, …) are computed by code, never by the model (ADR-0007). | Company → *Financials* |
| **Research** | A chat assistant: a LangGraph supervisor plans the work and delegates it to six specialists:<br>• research<br>• verification<br>• analytics<br>• comparison<br>• extraction<br>• reporting<br><br>**Only verified Claims reach the answer** (ADR-0012). When nothing can be verified, the answer says what was missing. Sessions and Research reports are saved and can be exported. | `/research` |
| **Schemas & Extraction** | The FDI standard schema (read-only) plus your own schemas or forks. Versions are immutable and each has a change note. Extraction runs across Reports re-read only stale Fields; draft runs are dry runs. Values can be reviewed, and results export to CSV or XLSX. | `/schemas` |
| **Audit log** | An append-only record of who did what, written in the same transaction as the change (ADR-0018). | `/audit` |
| **LLMOps** (admin) | Every model call is traced to a self-hosted Langfuse. Prompts and model configs are versioned in Postgres; a change goes live only after an eval shows no regression and an admin approves it (ADR-0024, ADR-0025). | `/prompts` |

## Architecture at a glance

```
             Next.js UI (:3000)  ──fetch + SSE──►  FastAPI api (:8000)
                                                    │  JWT gate (ADR-0002)
                                                    │  /api/v1 + legacy routes
              ┌─────────────────────────────────────┼──────────────────────────┐
              │ outbox (ADR-0010)                   │                          │
              ▼                                     ▼                          ▼
   RabbitMQ ─► worker      (queue celery)    Postgres 18                 MinIO (artifacts,
            │   ingestion stage DAG          ├ app tables                  content-addressed)
            │   jobs, fact projection        ├ graph_node / graph_edge
            └► agent-worker (queue fdi.agent)├ financial facts            Milvus (dense + BM25)
                LangGraph supervisor +       ├ langgraph checkpoints      Redis (results, limits)
                specialists                  └ audit, registry, usage
   outbox-relay (fdi-agent relay)            Azure DI (OCR) · Azure OpenAI (LLM) · BGE-small (local)
```

The backend (`backend/src/fdi`) is packaged as 13 business modules under `fdi/modules/`. Lowest first:

```
identity, audit, llmops, usage, jobs, documents, companies, facts, retrieval, extraction, agents, research, evaluation
```

A module imports only from the modules below it, and only through their public API. `lint-imports` enforces this (ADR-0027). Start with [`docs/architecture/modular-monolith.md`](docs/architecture/modular-monolith.md); it also traces one research question through the code, file by file.

## Repository layout

| Path | What's there |
|---|---|
| `backend/` | Python 3.13 package `fdi`: API, Celery workers, CLIs, Alembic migrations (head `0039`), tests. See [`backend/README.md`](backend/README.md). |
| `frontend/` | Next.js 16 app, with API types generated from a committed OpenAPI snapshot. See [`frontend/README.md`](frontend/README.md). |
| `docker/` | Compose files:<br>• `compose.yml`: dev stack<br>• `compose.laptop.yml`: low-memory overlay<br>• `compose.obs.yml`: joins the Langfuse network<br>• `compose.prod.yml`: production, behind Caddy |
| `observability/` | The self-hosted Langfuse stack (separate Compose project `fdi-obs`). |
| `scripts/` | Evaluation and tooling:<br>• `score_pipeline.py`, `eval_answers.py`, `eval_user_scenarios.py`, `failure_matrix.py`, `agent_load_test.py`<br>• taxonomy builders<br>• `obs_init_env.py` |
| `docs/` | ADRs, architecture, operations runbooks, ground truth and benchmarks, technical reference. Index: [`docs/README.md`](docs/README.md). |
| `CONTEXT.md` | The domain glossary (Company, Report, Concept, Observation, Claim, Evidence, …). Use these words. |

## Quick start (local)

### 1. Prerequisites
- **Docker Desktop.** On Windows, use the WSL2 backend; tuning notes are in [`docs/operations/laptop-stack.md`](docs/operations/laptop-stack.md).
- **[uv](https://docs.astral.sh/uv/) and Python 3.13:** `uv python install 3.13`.
- **Node 24 with corepack:** run `corepack enable`. The frontend uses pnpm 9.
- **Access to `ghcr.io`.** The MinIO image is a digest-pinned mirror in this project's GitHub Container Registry (ADR-0001), so run `docker login ghcr.io` first.
- **Azure credentials** to process real Reports:
  - Azure Document Intelligence: `FDI_AZURE_DI_*`
  - Azure OpenAI: `FDI_GPT_*`

### 2. Configure

```powershell
Copy-Item .env.example .env
# Required, no default: generate a JWT signing secret and paste it into FDI_AUTH_SECRET
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
# Fill in FDI_AZURE_DI_ENDPOINT/KEY and FDI_GPT_ENDPOINT/KEY/DEPLOYMENT for real processing.

# Bind-mounted data folders (COMPOSE_DATA_ROOT in .env points at F:/fdi-data by default)
"postgres","minio","redis","rabbitmq","etcd","milvus" | ForEach-Object {
    New-Item -ItemType Directory -Force "F:/fdi-data/$_" | Out-Null
}
```

The app **rejects unknown `FDI_` variables**, so run Compose from a shell with no stray `FDI_` variables exported. Compose also substitutes shell variables over `.env`.

### 3. Start the stack

```powershell
docker compose -f docker/compose.yml --env-file .env --profile ui up -d
```

- **`--env-file .env` is required.** With `-f docker/compose.yml` the project directory is `docker/`, so without it Compose looks for `docker/.env` and injects empty `FDI_*` values.
- **`--profile ui`** adds the frontend. It is the only profile; everything else always starts.
- **The `migrate` one-shot** runs `alembic upgrade head`, creates the LangGraph checkpoint schema and seeds the prompt/model registry. The app services wait for it.
- **Host-port clashes:** if another program already holds a default port (5432, 6379, 8000, 9000, …), create a local `docker/compose.override.yml` with your own port mappings and pass it as an extra `-f` after `compose.yml`. That file is gitignored and is **not** loaded automatically when you use `-f`.

### 4. Create your user

There is no self-signup (ADR-0002); accounts are created from the CLI:

```powershell
docker compose -f docker/compose.yml --env-file .env exec api fdi-admin create-user --email you@example.com
docker compose -f docker/compose.yml --env-file .env exec api fdi-admin grant-admin --email you@example.com  # optional
```

- `create-user` prints a generated password once. Pass `--password` to choose your own.
- An admin can see everyone's Audit log and the **Prompts & models** screen.

### 5. Process your first Report

1. Open http://localhost:3000 and sign in.
2. Go to **Companies**, choose **Add company**, and enter the name and CIN.
3. Open the Company, choose **Upload report**, and upload an annual-report PDF. Processing starts on its own; the Company's **Reports** tab shows its progress.
4. Once processing finishes, open **Financials** for the facts, or **Research** to ask questions such as *"Compare TCS and Reliance Industries revenue from operations in FY2024-25"*.

The API listens on http://localhost:8000. Only `/auth/*`, `/health` and `/ready` are public; every other route needs `Authorization: Bearer <access token>` from `POST /auth/login`. Interactive API docs (Swagger UI, ReDoc) are deliberately not served. The OpenAPI document is generated offline (see [`backend/README.md`](backend/README.md)).

### On a laptop

`docker/compose.laptop.yml` fits the stack into a smaller Docker VM:
- one Celery worker serves both queues;
- Milvus uses its built-in etcd;
- every service has a memory limit.

```powershell
docker compose -f docker/compose.yml -f docker/compose.laptop.yml --env-file .env --profile ui up -d
docker compose -f docker/compose.yml -f docker/compose.laptop.yml --env-file .env exec api fdi-mirror replay   # once: fill the new Milvus from stored artifacts
```

Measurements and WSL2 settings are in [`docs/operations/laptop-stack.md`](docs/operations/laptop-stack.md).

### LLM observability (optional)

Langfuse runs as its own Compose project. Start it, then restart the app with `-f docker/compose.obs.yml` so the app joins its network:

```powershell
python scripts/obs_init_env.py --admin-email you@example.com   # writes observability/.env, prints FDI_LANGFUSE_* for your .env
docker compose -f observability/compose.yml up -d              # UI on http://localhost:9516
```

The full procedure, including `fdi-agent setup-langfuse` and retention, is in [`docs/operations/llm-observability.md`](docs/operations/llm-observability.md). Sentry error reporting is optional (`FDI_SENTRY_DSN`) and never receives prompt or answer content (ADR-0024).

## Tests and quality gates

Backend, from the repo root:

```powershell
uv run --directory backend ruff check .
uv run --directory backend mypy --strict src
$env:PYTHONUTF8=1; uv run --directory backend lint-imports --config .importlinter
uv run --directory backend pytest tests/unit -q          # fast, no containers
uv run --directory backend pytest tests/integration -q   # testcontainers: needs Docker, ~40 min
```

Frontend, from `frontend/`:

```powershell
pnpm install
pnpm lint; pnpm typecheck; pnpm check:api; pnpm exec vitest run; pnpm build
```

**Opt-in suites**, skipped unless configured:

| Suite | How to enable | Needs |
|---|---|---|
| `pytest -m milvus` | set `FDI_MILVUS_URI` | a reachable Milvus |
| `pytest -m azure` | Azure credentials | live Azure calls |
| `pytest -m bge` | `FDI_RUN_BGE_TEST=1` | the real BGE model |
| `tests/e2e` | `FDI_E2E_EMAIL` and `FDI_E2E_PASSWORD` | the stack running on `localhost:8000` |
| `pnpm e2e` (Playwright) | `E2E_BASE_URL`, `E2E_EMAIL`, `E2E_PASSWORD` | the stack running; spends Azure credit |

A skipped suite verified nothing; it did not pass.

Why `PYTHONUTF8=1`: on Windows, `lint-imports` crashes on cp1252 output and exits 1 exactly as if a contract were broken.

**CI** (`.github/workflows/ci.yml`) has five jobs:

| Job | What it runs |
|---|---|
| backend | ruff, mypy, lint-imports, unit tests, migration-drift check (`alembic upgrade head && alembic check`), integration tests |
| frontend | lint, typecheck, API-type drift check, vitest, build |
| compose | renders the dev, laptop and prod files; in prod, checks that only the edge proxy publishes ports |
| images | on `main` only: builds and pushes multi-arch images to GHCR |
| images-merge | creates the multi-arch manifest (`sha-<short>` and `latest`) |

## Architecture rules

1. **Each module's `domain/`, and `fdi.shared`, are pure:** no I/O, config, clock or randomness. `lint-imports` enforces this.
2. **Modules import downward only, through public APIs.** Rulings are in `docs/architecture/modular-monolith-rulings.md`.
3. **Never `async def` under `@app.task`.** Celery reports SUCCESS and does nothing. An AST test enforces this.
4. **Never build an event loop, engine or pool at import time.** `fork()` copies the loop without its thread and hangs silently. The Celery app also reads its Settings lazily, the first time its config is read.
5. **Bind the correlation ID before `asyncio.run()`.** contextvars are copied in, not out.
6. **Prefork workers only.** Concurrency comes from `FDI_WORKER_CONCURRENCY` and `FDI_AGENT_WORKER_CONCURRENCY`, never from a `--concurrency` flag.
7. **Financial arithmetic is done by deterministic services, never by a model** (ADR-0007). **An answer contains only verified figures** (ADR-0012).

## Project history

| When | Milestone |
|---|---|
| 2026-07 → 09 | **Ingestion platform** (SP-1 … SP-16): walking skeleton, Azure DI OCR, structural intelligence, AST and graph, ontology, embeddings and hybrid retrieval, the Financial Object Graph. |
| 2026-10 → 11 | **Agent system** (S1–S10, [`docs/architecture/2026-11-21-agent-system-design.md`](docs/architecture/2026-11-21-agent-system-design.md)): S1 benchmark baseline, Company registry, dynamic extraction, unified retrieval, Financial facts, agent runtime, supervisor, specialists, frontend, hardening. |
| 2026-11 | **UX redesign** (epic #90): four sections, Companies & Filings, Research chat, schema builder, Extraction runs, Audit log. |
| 2026-12 | **LLMOps** phase 1 (tracing, epic #107) and phase 2 (prompt/model registry, epic #124).<br>**Structure graph moved** from Neo4j to Postgres (ADR-0026).<br>**Modular-monolith restructure** (ADR-0027).<br>**Layer 7** user-simulation evaluation.<br>**Fixes from that evaluation's live run:** concept and metric lookup, misspelled company names, gap-aware answers.<br>**Frontend redesign** ("quiet precision", ADR-0028, PR #159): a token-based design system, a grouped sidebar with command palette and keyboard shortcuts, and redesigned screens. |

Issues and epics are tracked in GitHub Issues.

## Known caveats

- **MinIO is a frozen, mirrored image and knowingly unpatched** for CVE-2025-62506 (ADR-0001).
  - Upstream is archived, so the final release is mirrored to GHCR and pinned by digest.
  - The risk is accepted because MinIO is reachable only inside the Docker network in production.
  - `docker/compose.yml` publishes MinIO's ports for local tools, so **never run the dev stack on a reachable host**.
- **The dev stack is not hardened.** Production uses `docker/compose.prod.yml`, where the Caddy edge proxy is the only service that publishes ports. See [`docs/operations/deploy-day-runbook.md`](docs/operations/deploy-day-runbook.md).
- **`consumer_timeout` in `docker/rabbitmq.conf` has no effect.** RabbitMQ 4.3 applies it only to quorum queues, and Celery declares classic queues.
- **Milvus has been seen to abort** (exit code 134), including in the single-container embedded-etcd mode the laptop overlay uses.
  - The API keeps running without vector search, because the vector store is optional at startup.
  - `/ready` probes only Postgres, MinIO and the broker, so check the Milvus container itself.
  - To recover, restart Milvus, then run `fdi-mirror replay` if the collection is empty.
