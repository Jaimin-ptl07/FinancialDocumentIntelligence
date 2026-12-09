---
status: accepted
---

# The backend is a modular monolith, packaged by business module

The backend (`backend/src/fdi`, about 52k lines in 244 files) was organised by technical layer only: `core` (pure logic, 85 files in one folder), `pipeline` (orchestration and services, 81 files), `platform` (adapters), `api` and `workers`. Every business flow was spread across all five trees and grouped only by filename prefix (`agent_*`, `fog_*`, `retrieval_*`). Following agentic research meant jumping between `core/agent*.py`, `core/claims.py`, `pipeline/supervisor.py`, nine `pipeline/agent_*.py` files, `platform/agent.py`, `platform/checkpoint.py`, `platform/db/agent_repository.py`, `api/v1/agent_runs.py` and a 1,488-line `api/routes.py`. Four god files (`api/routes.py`, `api/schemas.py`, `platform/db/models.py` at 1,645 lines and `platform/db/repository.py` at 1,789) were shared by every capability.

The owner uses this codebase to learn and to practise maintaining a codebase, so the structure should be one a Python backend engineer recognises at once and can trace. Spec: `docs/superpowers/specs/2026-12-08-backend-modular-monolith-design.md` (its "As built" section lists where execution deviated). Guide to the result: `docs/architecture/modular-monolith.md`. Where each old file went: `docs/architecture/modular-monolith-path-map.md`.

## Decisions

- **One business capability lives in one folder,** `fdi/modules/<module>/`, with the same skeleton everywhere: a pure `domain/`, `service(s)`, `repository`/`repositories`, `models`, `schemas`, `dependencies`, `router(s)`, and optional `ports`, `presenters`, `stages/`, `infrastructure/` and `cli.py`. A file over about 800 lines becomes a package of the same name. Thirteen modules: identity, audit, llmops, usage, jobs, documents, companies, facts, retrieval, extraction, agents, research, evaluation.
- **Everything else sits outside `modules/`, in fixed layers** (rule 1): `cli` > `main : lifespan` > `api | workers` > `modules` > `infrastructure` > `observability` > `core | shared`. `fdi/core` now means app plumbing (config, logging, security); the old pure domain moved into each module's `domain/`. `fdi/infrastructure` keeps only adapters with no module types; an adapter that implements a module's port lives in that module's `infrastructure/`.
- **The module order was measured, not guessed.** The import graph was measured with the planned map applied, and every cycle was broken by moving a type down, injecting a port or registering a callback, never by an ignore. The order, lowest first, is identity → audit → llmops → usage → jobs → documents → companies → facts → retrieval → extraction → agents → research → evaluation (rule 4).
- **agents is the generic runtime; research is the agentic-research application on top of it** (R3.1). agents owns runs, checkpoints, the tool registry and generic tools, claims, prompts, the model-client port and adapter, and the conversations' rules and storage. research owns the supervisor graph (split by concern under `research/supervisor/`), the graph catalogue, the specialists' registry, verification, sessions, reports, the conversation services and routes, and `/ask`.
- **Cross-module reads use Option 1** (decided by the owner). A module's `repository`/`repositories`, and only those, may import another module's `models` for read-only joins, so every existing query kept its exact SQL. Strict per-module table isolation (Option 2) was rejected for now because it would rewrite queries and change behaviour.
- **Cross-module writes go through the owning module** (R10.1). A write to another module's table goes through that module's public repository or service, in the same session and order as before. Option 1 covers reads only.
- **Another module's ORM row may be named as a type only** (R11.1), for rows its owner's public API returned: annotations, `isinstance` and attribute reads, never queries, construction or mutation. Each such file is a named, commented `allowed_importers` entry on the owner's models contract. One accepted exception (R17.1): research builds agents' `AgentToolInvocationRow` only to pass it to agents' public `RunContext.record_tool_call`, which performs the write.
- **A module's public API is its `__init__` plus its `domain` package** (rule 5). Every other child is protected by an import-linter contract pair per module. The `__init__` is lazy (PEP 562, R12.1): `_EXPORTS` maps each public name to its module, with a `TYPE_CHECKING` block for navigation. Importing a pure domain stays light, and an Option-1 read of a higher module's models does not run that module's services at import time.
- **Response mappers live in `presenters.py`** (R11.5), beside `dependencies.py`, which holds FastAPI request dependencies only. Nothing imports from a router.
- **Lower modules never import higher ones to call them; the higher one registers** (R3.2–R3.4). jobs runs handlers each module registers; the outbox sweeps stale rows through per-topic sweepers; companies' Report erase runs hooks that retrieval and facts register; the prompt catalogue is assembled at the composition root. `fdi/workers/composition.py` does all registration, in the call order the code always used.
- **Routes that combine several modules stay at app level** (R15.1): job status/result, `/analytics` and the health probes are `fdi/api/routers/*`. `fdi/api/router.py::include_routers` includes every router at the exact position it always had.
- **Celery tasks stay in `fdi/workers/tasks.py`** (R15.2), beside their wiring; modules own the work the tasks call. The four task names (`fdi.run_stage`, `fdi.project_facts`, `fdi.run_job`, `fdi.run_agent`) and the queues are unchanged.
- **Console scripts are thin roots** (R19.1): `[project.scripts]` points at `fdi/cli/<name>.py`, which delegates to `fdi/modules/<m>/cli.py`. A command that composes several modules (`fdi-agent`, `fdi-facts`, `fdi-mirror`) stays whole in `fdi/cli/`. The nine command names are unchanged.
- **The move changed no behaviour.** HTTP paths, methods, operation ids, response models and route registration order, the OpenAPI documents, ORM metadata, Celery task names, console scripts and configuration are identical. Committed freeze snapshots (`backend/tests/unit/architecture/`) proved it on every PR, alongside ruff, `mypy --strict`, `lint-imports`, the unit suite and the integration suite. There are no compatibility shims at old paths.

## Considered options

- **A modular monolith, packaged by business module, layered inside each module** (chosen). It is the most rework (every file moved and every import changed), but one capability lives in one folder and both purity and module boundaries are enforced in CI.
- **The reference FastAPI layout as written,** with top-level `api/ schemas/ models/ services/ repositories/ infrastructure/`. It is familiar, but it is still package-by-layer: research would stay spread across five folders, and the pure-domain rule would have no home.
- **Keep the global layers and add per-feature sub-folders** (`core/agents/`, `pipeline/agents/`, ...). It is the least churn, but one flow would still span four parallel trees.
- **Strict per-module table isolation (Option 2).** Each module would read only its own tables and expose read models for the rest. It is the cleaner end state, but it rewrites queries, which a zero-behaviour-change move cannot do.

## Consequences

- One capability is one folder. The research trace is now research's router → `research/services` → agents' runtime (`AgentRunService.submit`, then the worker's `execute`) → the supervisor graph (`research/supervisor/graph.py`) → agents' tool registry → the retrieval, facts, companies and extraction services. The guide spells it out step by step.
- The boundaries are checked in CI: 32 import-linter contracts and the freeze, fresh-import-cycle and boundary tests. A new top-level package, an upward module import, a reach into another module's internals or an impure domain import fails the build.
- Option 1 keeps a known coupling: repositories still join other modules' tables, and the module order is what keeps those joins one-way. Lazy `__init__`s are needed because those reads import higher modules' `models` packages.
- Moving a model between modules can change SQLAlchemy's insert order within one flush. Every foreign-key pair without a `relationship()` was audited (R13.1); new moves must repeat that check.
- Branches cut before the restructure (`feat/l7-user-simulation`, `feature/ex-2-l3-extraction`) need rebasing with the path map.
- LangGraph checkpoints store plain values, not class paths, so in-flight Agent runs survive the move.

### Follow-ups (not done in the restructure)

- **Unique OpenAPI component names (R11.4).** companies' and research's `ReportOut` and `ReportListOut` pin `__module__` (`fdi.api.v1.companies`, `fdi.api.v1.research`) so the OpenAPI component names, and the frontend's generated types, stay byte-identical. Rename them to unique class names and regenerate the frontend types, as a deliberate API-document change.
- **A DTO signature for `RunContext.record_tool_call` (R17.1),** so research no longer constructs agents' ORM row. The named R11.1 row-type entries are candidates for the same treatment.
- **A shared pytest plugin for the agent-runtime fixtures.** Research's integration tests still live in `tests/integration/agents/runtime/` because they share that directory's `conftest.py`; lift the fixtures into a plugin and move the tests to `tests/integration/research/`.
- **Restore an application-tier "no asyncpg" contract.** The old `pipeline-no-asyncpg` contract was dropped in the final cleanup. The only direct asyncpg importer under `modules/` is `agents/infrastructure/notify.py`, so a contract forbidding asyncpg in every module's application tier would pass today.
- **Open issues found during the move (pre-existing, unchanged by it):**
  - `alembic check` reports index and unique-constraint drift on 8 objects (also at the restructure's base commit).
  - An order-dependent flake in the agent-ops unit test: the Celery app calls `get_settings()` at import, which fails without the `FDI_` environment unless the worker app was imported first.
  - Milvus tests fail when `FDI_MILVUS_URI` is set: the BM25 fixture lacks `basis`, and the Milvus contract test needs `auth_secret`.
