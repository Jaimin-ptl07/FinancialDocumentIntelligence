# FDI Technical Documentation

> A code-level reference for the Financial Document Intelligence platform: backend,
> frontend, data stores, APIs, tooling and operations. Regenerated 2026-12-12 from `main`
> at 94a1104 (871 commits, 2026-07-15 → 2026-12-11), after the modular-monolith
> restructure (ADR-0027) and the move of the structure graph to Postgres (ADR-0026).
> Re-verify when `main` moves, in particular: dependency versions (`backend/uv.lock`,
> `frontend/pnpm-lock.yaml`), image tags (`docker/compose*.yml`,
> `observability/compose.yml`), the stage table
> (`backend/tests/unit/architecture/snapshots/stages.json`), the route list
> (`snapshots/routes.json`, `frontend/lib/api/v1-openapi.json`) and the Alembic head.

## Reading order

New to the codebase? Read in numbered order. Looking for one thing? Use the map below.
Domain terms (Company, Report, Observation, Financial fact, Claim, Evidence, Agent run,
...) are defined in [`CONTEXT.md`](../../CONTEXT.md).

| # | Document | What it covers |
|---|---|---|
| 1 | [01-overview.md](01-overview.md) | What the system is; the flows (ingestion DAG · facts projection · research agent · extraction) and the cross-cutting audit/usage/LLMOps/evaluation; lifecycle of a Report; project history through 2026-12; the invariants |
| 2 | [02-tech-stack.md](02-tech-stack.md) | Languages, libraries, stores, the Langfuse stack and cloud services, with declared and locked versions and the recorded rationale |
| 3 | [03-backend.md](03-backend.md) | The modular monolith (13 modules, import-linter contracts); FastAPI/Celery entry points; the stage framework and caching; stage catalog; facts; retrieval; agent runtime and supervisor; extraction; LLMOps |
| 4 | [04-data-stores.md](04-data-stores.md) | Postgres tables and the Alembic chain, MinIO key layout and artifact shapes, the Milvus collection, the Postgres structure graph, LangGraph checkpoints |
| 5 | [05-api.md](05-api.md) | HTTP endpoints (159 operations, 112 under `/api/v1`) grouped by area, auth, and conventions |
| 6 | [06-frontend.md](06-frontend.md) | Routes grouped as Analyze (Companies, Research), Data (Schemas & Extraction, Audit log) and admin-only Configure (Prompts & models); the app shell, command palette and shortcuts; components, `lib/` data layer, SSE; the "quiet precision" design system (ADR-0028); tests, screenshots and axe checks |
| 7 | [07-setup-and-operations.md](07-setup-and-operations.md) | Prerequisites, first-time setup, env vars, compose files and port remaps, first user, tests and gates, CI, scripts, known caveats |

## The system in six lines

1. **Upload** an annual-report PDF into a Company (`POST /api/v1/companies/{id}/reports`)
   → checksum-deduped, versioned under a `doc_key`, OCR dispatched automatically.
2. A **content-addressed Celery DAG** of 23 stages runs: Azure DI OCR → structure repair →
   AST → structure graph (Postgres) / semantic classification (Azure OpenAI) / provenance /
   basis / issuer (CIN → Company) → chunks → local BGE embeddings → Milvus (dense + BM25).
3. The **FOG** stages turn every statement and note row into a provenance-carrying
   LineItem, map it onto 578 taxonomy Concepts (memory → lexical → one billed model call
   for the residue), and reason; the worker then **projects Financial facts** into
   Postgres, with 13 code-computed Metrics.
4. **Research**: a question becomes an Agent run — a LangGraph supervisor with
   specialists (research, extraction, analytics, comparison, reporting) calling retrieval
   and fact tools, with every figure verified before it may appear in the streamed answer.
5. **Extraction schemas and runs** (immutable versions, forks, dry-run drafts, review,
   CSV/XLSX export), an append-only **Audit log**, and **LLMOps** (self-hosted Langfuse,
   eval- and admin-gated prompt/model registry) sit beside it.
6. **Every number is auditable and every expensive step cached**: page + polygon
   provenance, formula-carrying Metrics, artifact keys that embed stage versions, so
   re-runs are free and a backfill is a version bump.

## Related project documentation

- [`CONTEXT.md`](../../CONTEXT.md) — domain glossary
- `docs/adr/` — architecture decision records 0001–0027
- `docs/architecture/modular-monolith.md` — module map, import rules, research-flow trace,
  how to add a module/route/stage/CLI; `modular-monolith-path-map.md` maps old paths to new
- `docs/architecture/2026-11-21-agent-system-design.md` — the agent system design (S1–S10)
- `docs/operations/` — deploy-day runbook, laptop stack, LLM observability, release
  checklist, failure matrix
- `docs/architecture/ingestion-roadmap.md`, `docs/architecture/pipeline-end-to-end.md`,
  `docs/architecture/retrieval-roadmap.md` — ingestion and retrieval history (pre-restructure
  paths)
- `docs/superpowers/specs/` & `docs/superpowers/plans/` — per-sub-project designs and TDD plans
- `docs/groundtruth/` — the hand-keyed truth corpus, the `/ask` benchmark, the Layer 7
  user-simulation scenarios and the adversarial set
