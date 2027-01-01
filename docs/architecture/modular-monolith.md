# The backend as a modular monolith

How `backend/src/fdi` is organised, which rules keep it that way, where each
capability lives, and how one request travels through it. Read this before
changing the backend's structure, and when you need to find something.

- Decision record: [ADR-0027](../adr/0027-modular-monolith-by-business-module.md).
- Design (with its measured module order and every placement ruling):
  [the restructure spec](../superpowers/specs/2026-12-08-backend-modular-monolith-design.md).
- Every ruling cited as `R<task>.<n>` or "Ruling N" in the code, tests,
  `.importlinter` and these docs:
  [modular-monolith-rulings.md](modular-monolith-rulings.md).
- Where each pre-restructure file went (historical):
  [modular-monolith-path-map.md](modular-monolith-path-map.md).

## 1. The idea in one paragraph

One business capability lives in one folder, `fdi/modules/<module>/`, and
every module has the same inside: a pure `domain/`, application `services`, its
own `repository`, ORM `models`, Pydantic `schemas` and FastAPI `router(s)`.
Modules depend on each other in one fixed order and only through each other's
public API. Everything that is not a business capability -- the app factory,
the Celery worker, console scripts, configuration, shared adapters -- sits
outside `modules/`, above or below them. [import-linter](https://import-linter.readthedocs.io/)
checks all of it in CI (`backend/.importlinter`), so the folders cannot drift
back into "everything imports everything".

## 2. The tree

```
backend/src/fdi/
├── main.py              FastAPI app factory: create_app(), `app` (uvicorn fdi.main:app)
├── lifespan.py          the API's composition root: builds engine, clients, registries
│
├── cli/                 console-script roots (one thin file per command)
├── api/                 HTTP entrypoint only
│   ├── router.py        include_routers(app): every router, in registration order; v1_router
│   ├── routers/         app-level composition routers that read several modules
│   │                    (health, job_results, analytics)
│   ├── errors.py        RFC 9457 problem+json handlers
│   ├── middleware.py    correlation id
│   └── openapi.py       the /api/v1 OpenAPI document for the frontend
├── workers/             Celery entrypoint only
│   ├── app.py           Celery app, queues, time limits
│   ├── composition.py   process-wide registries: stages, job handlers, sweepers,
│   │                    erase hooks, prompt catalogue (ALL_PROMPTS)
│   └── tasks.py         the pinned tasks (fdi.run_step, fdi.project_facts, fdi.run_job,
│                        fdi.run_agent, and for one release fdi.run_stage)
│
├── modules/             the 13 business modules (section 4)
│
├── infrastructure/      adapters with no module types, used by several modules
│   ├── db/              base.py (Base), engine.py (engine, SessionDep), listener.py,
│   │                    models_registry.py (imports every module's models)
│   ├── storage/         artifact_store.py (MinIO / S3)
│   ├── broker/          health.py
│   ├── llm/             model_policy.py (retry, backoff, budget, chat helpers)
│   ├── ocr/             azure.py (Azure Document Intelligence), page_count.py
│   └── embeddings/      bge.py (local BGE-small)
├── observability/       tracing, sentry, langfuse, correlation
├── core/                app plumbing: config.py (Settings), logging.py, security.py
└── shared/              tiny pure kernel: hashing, serialization, numbers, quantity,
                         reporting_unit, llm/ (call, pricing, usage)
```

Note that `fdi/core` is app plumbing (config, logging, security), not domain
logic. Before the restructure it was the pure domain; that code now lives in
each module's `domain/`.

### Inside a module

Every module uses the same skeleton. A file that does not apply is left out,
and a file that grows past ~800 lines becomes a package of the same name
(`services/`, `repositories/`, `routers/`, `domain/fog/`, ...).

```
modules/<m>/
├── __init__.py       the PUBLIC API: what other modules may use (lazy, see 5.1)
├── domain/           pure rules and value types: no I/O, config, clock or RNG
├── ports.py          Protocol seams the module needs (or ports/ if several)
├── service.py        application use cases (services/ if large)
├── repository.py     SQL for this module's tables (repositories/ if large)
├── models.py         this module's SQLAlchemy ORM classes
├── schemas.py        Pydantic request/response views
├── presenters.py     response mappers built from service objects (optional)
├── dependencies.py   FastAPI request-scoped dependencies (read from app.state)
├── router.py         FastAPI APIRouter (routers/ if several)
├── cli.py            the body of the module's console command, if it has one
├── stages/           pipeline stages whose artifacts this module computes
└── infrastructure/   adapters only this module uses (Milvus, Azure clients, ...)
```

A few modules have extra sub-packages or files named for what they hold:
`documents/pipeline/` (the stage framework), `agents/runtime/` and
`agents/tools/`, `research/supervisor/` and `research/tools/`,
`evaluation/candidates/`, and jobs' top-level application files
(`submission.py`, `limits.py`, `outbox.py`, `leases.py`, `dispatch.py`), which
sit in the application tier beside its `service.py` (rule 2 lists them).

## 3. The rules, and what enforces each

`backend/.importlinter` holds every contract. Run it from `backend/`, with
stdout NOT redirected (on Windows it exits 1 under a cp1252 redirect even
when every contract is kept):

```powershell
cd backend
uv run lint-imports --config .importlinter
```

| Rule | Contract(s) | What it enforces |
|---|---|---|
| 1. Entrypoint layers | `fdi-entrypoints`, `fdi-composition-root-workers` | `cli` > `main : lifespan` > `api \| workers` > `modules` > `infrastructure` > `observability` > `core \| shared`. `api` and `workers` may not import each other. `exhaustive = true`: a new top-level package under `fdi` fails until it is given a layer. In the API process only `fdi.lifespan` may name a worker module, and only `fdi.workers.tasks`. |
| 2. Layers inside a module | `fdi-module-layers` | `(routers) \| (router) \| (cli)` > `(dependencies) : (presenters)` > `(graphs)` > `(supervisor)` > `(services) : (service) : (pipeline) : (stages) : (runtime) : (tools) : ...` > `(repository) : (repositories) : (infrastructure)` > `(ports) : (models) : (schemas) : (erase) : (candidates)` > `(domain)`. In import-linter's notation `\|` marks independent siblings (they may not import each other), `:` siblings that may import each other, and `(x)` an optional layer a module may omit. A repository cannot call a service; a domain cannot touch a model. |
| 3. Domain purity | `fdi-domain-purity` | Every `fdi.modules.*.domain` and `fdi.shared` imports no sqlalchemy, fastapi, celery, httpx, redis, openai, langgraph, langchain_core, pymilvus, opentelemetry, sentry_sdk, asyncpg, `fdi.infrastructure`, `fdi.observability` or `fdi.core.config`. |
| 4. Module order | `fdi-module-order` | Modules import only downward: identity → audit → llmops → usage → jobs → documents → companies → facts → retrieval → extraction → agents → research → evaluation (lowest first). The single exception is Option 1: a module's `repository`/`repositories` may import another module's `models` for read-only joins. |
| 5. Public API only | `fdi-public-api-<m>` and `fdi-public-api-<m>-models` (a pair per module) | From outside, a module is reached only through `fdi.modules.<m>` (its `__init__`) and `fdi.modules.<m>.domain`. Every other child is protected. Its `models` may be imported only by repositories (Option 1), the models registry and the named row-type-use files (R11.1); no entrypoint imports a module's `models`. |
| R10.1 | `documents-no-usage-models` (and review) | Writes to another module's tables go through that module's public repository or service, never its ORM classes. |
| No driver in the application tier | `fdi-application-tier-no-asyncpg` | No module's routers, dependencies, presenters, services, stages, runtime, tools, jobs files or repositories import `asyncpg`; only adapters (`infrastructure/db/listener.py`, a module's `infrastructure/`) may. |

Besides import-linter, these tests guard the structure (all under
`backend/tests/unit/`):

- `architecture/test_behaviour_freeze.py`: committed snapshots of the route
  table (order included), the full OpenAPI, ORM metadata, the stage registry,
  Celery task names and console scripts. A restructure must leave them
  byte-identical; regenerate only for a deliberate change
  (`FDI_FREEZE_UPDATE=1 uv run pytest tests/unit/architecture -q`).
- `architecture/test_fresh_import_cycles.py`: imports every module package and
  every repository alone in a fresh interpreter (catches the "partially
  initialized module" cycles that Option 1 reads can cause), and checks that a
  lazy `__init__`'s `TYPE_CHECKING` imports, `_EXPORTS` and `__all__` agree.
- `architecture/test_public_routes.py`: exactly five routes (`POST /auth/login`,
  `/auth/refresh`, `/auth/logout`, `GET /health`, `/ready`) lack identity's
  `require_access_token`; every other route has it. The gate rides each
  `include_router` call, which the OpenAPI document cannot show.
- `test_v1_openapi_snapshot.py`: the frontend's committed `/api/v1` OpenAPI
  document is current.
- `test_stage_core_digest.py`: the FOG stages' code closure is pinned, so a
  change to how an artifact body is computed forces a version decision.
- `test_request_deps_boundary_imports.py`, `test_filings_facts_boundary_imports.py`,
  `llmops/test_llm_registry_router_imports.py`: name specific decouplings
  (R3.4, R3.5, R3.7, R3.8, R21.1) so a regression reads as the ruling it undoes.

## 4. The modules, and where to find things

Paths in the first table are relative to `backend/src/fdi/modules/` (so
`identity/...` is `backend/src/fdi/modules/identity/...`); paths in the second
table ("Outside the modules") are relative to `backend/src/`. Lowest first. A module may use any module above it in this table, never one
below.

| Module | What it owns | Where to find |
|---|---|---|
| **identity** | Invitees, login and tokens, the access-token gate, admin flag | gate and `CurrentUserDep`: `identity/dependencies.py`; `/auth/*`: `identity/router.py`; Invitee rows: `identity/models.py`; `fdi-admin` body: `identity/cli.py` |
| **audit** | The append-only audit log | event types: `audit/domain/events.py`; the `audited` route dependency and route→event table: `audit/dependencies.py`; writes: `audit/repositories/events.py`; subject summaries and backfill (Option-1 reads of every module): `audit/repositories/log.py`; `/api/v1/audit-events`: `audit/router.py` |
| **llmops** | Prompt and model registry, eval gate, run quality | registry services (seed, resolver, rules, gate, promotion): `llmops/services/`; eval runs (`LlmEvalRunRepository`): `llmops/repository.py`; gate constants and model config: `llmops/domain/`; `UsageLedger` port: `llmops/ports.py`; `/api/v1/admin/llm-registry`: `llmops/router.py` |
| **usage** | Spend caps, daily quotas, cost attribution | spend and cost: `usage/service.py`; ledger reads/writes and quota counters: `usage/repository.py`; `/api/v1/usage`: `usage/router.py` |
| **jobs** | API jobs, transactional outbox, dispatch, leases, per-Invitee limits, requests that are sent again | admission (`submit_job`): `jobs/submission.py`; `Idempotency-Key` (`IdempotencyDep`): `jobs/idempotency.py`; job runner and handler registry: `jobs/service.py`; outbox and relay publishing: `jobs/outbox.py`; the facts task's sender: `jobs/dispatch.py`; limits: `jobs/limits.py`; `GET /jobs`: `jobs/router.py` |
| **documents** | Report intake, artifact keys, the stage framework, document-level stages | stage framework (`Stage`, `REGISTRY`, `DagResolver`, `run`): `documents/pipeline/`; intake: `documents/services/intake.py`; artifact keys: `documents/domain/keys.py`; OCR/structure/AST/semantic/... rules: `documents/domain/`; stages: `documents/stages/`; OCR and semantic seams: `documents/ports/`; routes (intake, stage triggers, artifacts, costing, /ping-job): `documents/router.py` |
| **companies** | Company registry (CIN), name resolution, filings, Report erase, workspaces | registry: `companies/services/registry.py`; resolution: `companies/services/resolution.py`; filings and erase: `companies/services/filings.py`, erase hook types `companies/erase.py`; issuer stage: `companies/stages/issuer.py`; routes: `companies/routers/` |
| **facts** | Financial Object Graph (FOG), taxonomy and mapping, financial facts, calculation | FOG building/mapping/reasoning: `facts/domain/fog/`; facts, validation, coverage, Metrics: `facts/domain/`; `FinancialFactService`: `facts/service.py`; FOG stages: `facts/stages/`; `/api/v1/companies/{id}/financial-facts`, `/financial-history`, `/analytics/metrics`: `facts/router.py` |
| **retrieval** | Unified retrieval and Evidence, vector and graph stores, chunks | `RetrievalService` (retrieve, inspect): `retrieval/services/unified.py`; search, tables, graph queries, entities: `retrieval/services/`; seams: `retrieval/ports/{vector,graph,embeddings}.py`; Milvus and Postgres graph adapters: `retrieval/infrastructure/`; chunk/embedding/index/graph-load stages: `retrieval/stages/`; routes: `retrieval/router.py` |
| **extraction** | Extraction schemas, the extractor, Extraction runs, value review | schema rules: `extraction/domain/schema/`; extractor: `extraction/services/extractor/`; runs: `extraction/services/runs.py`, `extraction/services/execution.py`; Azure extractor client: `extraction/infrastructure/azure_extractor.py`; routes: `extraction/routers/` |
| **agents** | The generic agent runtime: runs, checkpoints, tool registry, tools, claims, prompts, conversations' rules and storage | run lifecycle (`AgentRunService`): `agents/runtime/runs.py`; `RunContext`: `agents/runtime/execution.py`; graph-spec contract: `agents/runtime/specs.py`; tool registry and research tools: `agents/tools/registry.py`; analytics tools: `agents/tools/analytics.py`; claims and answer policy: `agents/domain/`; prompts: `agents/prompts.py`; model client port and adapter: `agents/ports.py`, `agents/infrastructure/azure_agent.py`; checkpointer: `agents/infrastructure/checkpointer.py`; run-event wake-ups: `agents/infrastructure/notify.py`; `/api/v1/agent-runs`: `agents/routers/runs.py` |
| **research** | The agentic-research application: the supervisor graph, specialists, sessions, reports, conversations' services and routes, `/ask` | supervisor graph: `research/supervisor/graph.py` (state, output, tasks, scope, verification beside it); graph catalogue: `research/graphs.py`; specialists' registry: `research/tools/specialists.py`; sessions and reports: `research/services/`; routes (`/ask`, `/api/v1/conversations`, `/research`, `/research-reports`, `/reports`): `research/routers/` |
| **evaluation** | Benchmarks, scoring, judge, eval runner, datasets, LLM-registry evals | scoring and judge: `evaluation/domain/`; eval runner: `evaluation/services/runner.py`, `evaluation/services/eval_run.py`; registry draft evals: `evaluation/services/llm_eval/`; datasets: `evaluation/repositories/datasets.py`; `/eval`, leaderboard: `evaluation/routers/evals.py` |

Outside the modules:

| Looking for | Where |
|---|---|
| The app object and middleware | `fdi/main.py` |
| What the API builds at startup (engine, clients, graphs, registries) | `fdi/lifespan.py` |
| The order routes are registered in | `fdi/api/router.py` (`include_routers`) |
| A route that reads several modules (job status/result, /analytics, /health) | `fdi/api/routers/` |
| The Celery tasks and their wiring | `fdi/workers/tasks.py` |
| Which stages, job handlers, sweepers, erase hooks exist in a process | `fdi/workers/composition.py` |
| A console script | `pyproject.toml` `[project.scripts]` → `fdi/cli/<name>.py` → `fdi/modules/<m>/cli.py` |
| Settings and environment variables | `fdi/core/config.py` |
| `Base` and the session dependency | `fdi/infrastructure/db/` |

## 5. Conventions between modules

### 5.1 The public API is a lazy `__init__`

Each `fdi/modules/<m>/__init__.py` lists what other modules may use, in
`__all__`. Since R12.1 every module uses the lazy PEP 562 template: names are
in `_EXPORTS` (name → defining module), loaded on first access by
`__getattr__`, with a `TYPE_CHECKING` import block so mypy and the IDE can
navigate. Importing a module's pure `domain` therefore stays light, and an
Option-1 read of a higher module's models does not run that module's services
at import time. `research/__init__.py` is a short example.

### 5.2 Reading another module's tables: Option 1

Only a `repository.py` / `repositories/` file may import another module's
`models`, and only to read (joins, counts, existence checks). Every existing
query kept its exact SQL this way. Services, routers, stages and domain code
never import another module's models or repository.

### 5.3 Writing another module's tables: through its owner (R10.1)

A write to another module's table goes through that module's public
repository or service (for example `UsageRepository.record_ocr_usage`,
`DocumentRepository.set_report_link`), in the same session and order the code
used before. Option 1 covers reads only.

### 5.4 Row-type use (R11.1)

A module may name another module's ORM row class as a type only (annotations,
`isinstance`, attribute reads) for rows that the owner's public API returned.
No queries, construction or mutation. Each such file is a named
`allowed_importers` entry on the owner's models contract, with the comment
`row-type use (R11.1): <class>; no queries`. One accepted exception (R17.1):
research builds agents' `AgentToolInvocationRow` only to pass it to agents'
public `RunContext.record_tool_call`, which performs the write.

### 5.5 Presenters (R11.5)

Response mappers that build views from service objects, and the shared
`refused` helper, live in `presenters.py` beside `dependencies.py`. Nothing
imports from a router.

### 5.6 Registration instead of upward imports

A lower module never imports a higher one to call it. The higher one registers
itself at the composition root instead (`fdi/workers/composition.py`, imported
by the worker, the relay and the API):

| Registry | Owner | Who registers |
|---|---|---|
| Stage registry (`REGISTRY`) | documents | each module's `stages/__init__.py` |
| Job handlers (`JOB_HANDLERS`) | jobs | agents (ask), extraction, evaluation, research (reports), evaluation's `llm_eval` |
| Outbox stale sweepers | jobs | agents (agent runs), jobs (API jobs), documents (the steps of Reports, by their own lease) |
| Report erase hooks | companies | retrieval (vector delete, again after the commit), facts (locks its Companies before the rows go, rebuild after the commit) |
| Prompt catalogue (`ALL_PROMPTS`) | composition | every module's `PROMPTS` |
| Eval candidates | evaluation | evaluation's built-ins |

### 5.7 Adapters live with their port

An adapter that implements a module's port, or returns its domain types, sits
in that module's `infrastructure/` (Milvus and the Postgres graph store in
retrieval, the Azure agent client in agents, ...). `fdi/infrastructure/` keeps
only adapters with no module types.

### 5.8 ORM flush order follows the models' modules (R13.1)

SQLAlchemy orders inserts within one flush partly by mapper registration, which
depends on which module defines each model. Moving a model between modules can
flip the order of two inserts with a foreign key between them but no
`relationship()`. Today every such pair is flushed separately; when you move or
add models, check the pairs again.

## 6. Tracing the agentic research flow

This is the path of one question asked in the Research chat
(`POST /api/v1/conversations/{id}/messages`). A Research session's follow-up
(`POST /api/v1/research/{id}/messages`) takes the same path from step 3 on.
`/ask` (`modules/research/routers/ask.py`) joins at the end of step 3: its
`enqueue` calls `AgentRunService.submit` directly and writes no Conversation
or user message. Paths are relative to `backend/src/fdi/`.

**In the API process**

1. **Route.** `api/router.py` includes `modules/research/routers/conversations.py`
   under `/api/v1`, behind identity's access-token gate.
   `post_message` reads its dependencies: the session (`infrastructure/db/engine.py`),
   the caller (`modules/identity/dependencies.py`), the graph catalogue and run
   budget (`modules/agents/dependencies.py`, built in `lifespan.py` from
   `modules/research/graphs.py::default_graphs`), the dispatcher, limits and
   `Idempotency-Key` (`modules/jobs/dependencies.py`). If the key was answered
   before, that answer is sent again and nothing below happens
   (`modules/jobs/idempotency.py`; which routes, and how:
   [pipeline-end-to-end.md](pipeline-end-to-end.md) §7.10).
2. **Admission.** The route calls `modules/jobs/submission.py::submit_job`:
   one rate limit and quota for every expensive request, an `api_job` row, and
   an `enqueue` callback that creates the actual work. It records the answer
   under the key in the same transaction.
3. **The question and its run.** `enqueue` calls
   `modules/research/services/conversations.py::ConversationService.post`. It
   submits an Agent run of the `supervisor` graph through
   `modules/agents/runtime/runs.py::AgentRunService.submit` (the `agent_run`
   row, its first Agent task and an outbox row), then writes the user's
   message, linked to that run
   (`modules/agents/repositories/conversations.py`), all in the same
   transaction.
4. **Publish.** After commit, `modules/jobs/outbox.py`'s `OutboxDispatcher.flush`
   publishes the outbox row as the Celery task `fdi.run_agent` on the
   `fdi.agent` queue. If the broker is down, the outbox relay
   (`fdi-agent relay`, `cli/agent.py`) publishes it later. The route answers
   202 with the run id.

**In the agent worker**

5. **Task.** `workers/tasks.py::run_agent_task` (the Celery task, a sync wrapper)
   runs `_run_agent_async`, which builds `RuntimeDeps` (session
   factory, artifact store, model client, embedder, vector and graph stores,
   checkpointer from `modules/agents/infrastructure/checkpointer.py`, the graph
   catalogue, the prompt catalogue `ALL_PROMPTS`) and calls
   `AgentRunService.execute`.
6. **Run.** `AgentRunService._execute` (`modules/agents/runtime/runs.py`)
   pins prompt and model versions (llmops registry), claims the run's lease and
   stores the pin in that one transaction (the registry is never read while the
   run's row is locked), asks the graph spec to `build` its LangGraph
   `StateGraph`, and runs it with the Postgres checkpointer (thread id = run
   id), so a killed run resumes at its last step. Every node gets a `RunContext`
   (`modules/agents/runtime/execution.py`): model calls (`complete`), tool-call
   records, events, budget and cancellation checks (`guard`), Approvals.
7. **Supervisor graph.** The spec is
   `modules/research/supervisor/graph.py::SupervisorGraph`:
   `context → understand → scope → plan → research* → verify → synthesize → record [→ report]`.
   - `context` reads the Conversation's recent messages and verified Claims
     (and a Research session's Findings).
     A turn that answers a clarification or corrects the turn before is merged
     with the question it belongs to (`modules/research/supervisor/question.py`):
     that standalone question drives everything below; the message is stored as
     typed.
   - `understand` makes one model call that classifies the request and names
     Company, Fiscal years and basis (prompts: `modules/agents/prompts.py`,
     output models: `modules/research/supervisor/output.py`).
   - `scope` resolves Companies through `CompanyRegistry` (`modules/companies`;
     the node's readers are in `modules/research/supervisor/scope.py`); an ambiguous
     one becomes a clarifying question. A follow-up naming no Company carries the
     previous answer's scope, and relative periods ("last financial year", "the
     year before") are read in code against today and the Company's held Fiscal
     years (`modules/research/supervisor/periods.py`).
   - `plan` builds Agent tasks for the specialists; the plan is validated by
     `modules/agents/domain/plan.py` (helpers in `modules/research/supervisor/tasks.py`).
8. **Specialists think and act.** In `research` each running task alternates:
   - `_think`: one model turn with the specialist's prompt and only the tools
     that specialist may call (`ToolRegistry.schemas_for`). The call goes
     through `RunContext.complete` → `modules/agents/ports.py` (`AgentClient`)
     → `modules/agents/infrastructure/azure_agent.py` → `infrastructure/llm/model_policy.py`
     (retry, backoff, budget) → Azure OpenAI.
   - `_act` / `_call_tool`: the requested tool calls, through the registry
     `modules/research/tools/specialists.py::agent_registry`, which is
     `modules/agents/tools/registry.py::research_registry` plus the extraction
     (`modules/research/tools/extraction.py`), analytics (`modules/agents/tools/analytics.py`)
     and reporting (`modules/research/services/reports.py`) tools. `ToolRegistry.gate`
     decides whether the call needs the Invitee's Approval (the run then pauses);
     `ToolRegistry.call` validates arguments and runs the tool. Each call is
     recorded on `agent_tool_invocation` via `RunContext.record_tool_call`.
9. **Tools reach the lower modules.** A tool's `ToolEnv`
   (`modules/agents/tools/registry.py`) hands it FDI's services:
   - search and inspect tools → `modules/retrieval/services/unified.py::RetrievalService`
     (`retrieve`, `inspect`) → vector store (`modules/retrieval/ports/vector.py`,
     Milvus adapter in `modules/retrieval/infrastructure/milvus.py`), embedder
     (`infrastructure/embeddings/bge.py`), artifacts (`modules/documents`),
     graph store (`modules/retrieval/infrastructure/postgres_graph.py`);
   - fact and metric tools → `modules/facts/service.py::FinancialFactService`
     (`fact`, `calculate`, `history`) → `modules/facts/repository.py`;
   - `resolve_company` → `modules/companies/services/registry.py::CompanyRegistry`;
   - extraction tools → `modules/extraction` (schemas, Extraction runs).
   Results come back as Evidence (ids parsed by `modules/facts/domain/evidence.py`).
10. **Verify.** `verify` checks every new Claim. Figures are checked by lookup,
    with no model: `modules/research/supervisor/verification.py` reads the cited
    Evidence (`RetrievalService.inspect`), the Financial fact and recomputed
    Metrics (`FinancialFactService`), and hands them to the pure checks in
    `modules/agents/domain/claims.py`. Qualitative Claims are judged by a model
    on the cited text only. Before either, Evidence addressed to an AI is set
    aside (`agents/domain/planted_text.py`) and headline figures are compared
    with the Financial facts (`agents/domain/headline.py`). Key figures that fail get one more research round.
11. **Answer.** `synthesize` writes the answer from verified Claims only;
    `modules/agents/domain/answer_policy.py` rejects any unverified figure and
    renders the "not verified" section. Tokens stream to the Conversation as Run
    events. `record` saves Findings, Evidence snapshots and results into the
    Research session (`modules/research/repository.py`); `report` writes a Research
    report when a reporting task asked for one.
12. **Finish.** `SupervisorGraph.outcome` turns the final state into a
    `RunOutcome`. `AgentRunService._finish_done` stores the run's result and
    quality scores, writes the assistant message with its Claims and citations
    (`ConversationRepository.add_message`), appends `run.finished`, and marks the
    API job succeeded (`modules/jobs/repository.py`), all in one transaction.

**Back to the browser**

13. **Events.** Every event is a row on `agent_event`, written with a Postgres
    `NOTIFY` on the same transaction. The API holds one `LISTEN`
    (`modules/agents/infrastructure/notify.py`); the SSE endpoint
    `GET /api/v1/conversations/{id}/events` (`modules/research/routers/conversations.py`)
    wakes on it and streams the activity and answer. Event payload contracts:
    `modules/agents/routers/events.py`. A run's own events and Approvals:
    `/api/v1/agent-runs/{id}/...` (`modules/agents/routers/runs.py`).
14. **Result.** For `/ask`, the client polls `GET /jobs/{id}/result`
    (`api/routers/job_results.py`), which re-validates the job's body with
    `modules/agents/schemas.py`.

The legacy `ask` graph (`modules/research/graphs.py::AskGraph`, S6's single-agent tool
loop over `modules/agents/tools/retrieval.py`, whose one tool is `search` since #64;
nothing submits to it now) and the `research_report` graph
(`modules/research/services/reports.py`) run on the same runtime and take the same
path from step 5.

### Other flows, briefly

- **Report ingestion.** `POST /documents` (`modules/documents/router.py`,
  `intake_router`) → `modules/documents/services/intake.py` stores the PDF and its
  key. An upload into a Company also queues the first step, in the same transaction
  (`modules/documents/services/processing.py::request_processing`); `POST /documents`
  does not. A queued `stage_run` row is the work that is owed, and Postgres is the
  queue: `services/dispatching.py` sends the rows that are due to RabbitMQ, at most
  `FDI_STEP_LIMIT_TOTAL` at a time, or within the limit of its lane (`domain/lanes.py`) → `workers/tasks.py::run_step_task` →
  `modules/documents/pipeline/step.py` claims the row under a lease, runs the stage
  from `REGISTRY` (OCR, structure, AST, ... in
  `modules/documents/stages/`; issuer and filing in `modules/companies/stages/`; FOG and facts in `modules/facts/stages/`;
  chunks, embedding, index, graph load in `modules/retrieval/stages/`). Artifacts are
  content-addressed in object storage (`modules/documents/domain/keys.py`). The end of
  a step and the steps it makes due are one transaction, and the worker then sends
  what is due. Whoever commits a step sends it at once (`StepDispatcher.flush`), but
  nothing depends on that: a message that finds its step finished, running or over the
  limit starts nothing. Every tick the relay (`fdi-agent relay`) sends what is
  due, a step whose worker was lost is ended and queued again (`sweep_lost_steps`),
  and every five minutes a Processing run with nothing open is settled (`repair_runs`).
  A step that fails is classified (`pipeline/failures.py`) and, in the transaction that
  records it, queued again with a later `available_at`, or left stopped
  (`services/retries.py`); a result that has gone is made again once if that is free
  (`services/lost_results.py`). What a person is told of it is `services/status.py`, and
  their Retry `services/report_retry.py`. Admins see every stopped step and the services
  (`stopped_router.py`, `services/stopped_steps.py`, `services/processing_health.py`, which
  also answers the alerts of `agents/runtime/ops.py`). A step's model calls go through `services/paid_calls.py`,
  which saves each answer with its usage and cost as it arrives (`semantic` and `fog_mapping`),
  and the submission of `ocr` through `services/ocr_operations.py`, which records it before
  it is sent.
  While Azure, MinIO or Milvus is away, the steps that need it wait without using attempts
  (`domain/health.py`, `services/outages.py`, and the table `service_health` that all
  workers share). The run then ends `complete`, `with_gaps` or `stopped`
  (`settle_run`).
  An admin can have Reports processed together in a Batch (`services/batches.py`, routes in
  `batch_router.py`). Its first steps are queued from the start and stay there while the
  Batch is a draft or paused: `held_back` in `repositories/batches.py` is the one definition
  of that, used by the dispatcher, the claim and the check for steps that waited a day. A
  step also asks before each question to a model (`ask_batch` in `services/paid_calls.py`)
  and each PDF it sends (`_begin` in `services/ocr_operations.py`), and gives its place back
  as if the attempt had not begun (`StepYield`). Both ask `why_stop` in
  `services/spending.py`, which also pauses a Batch that has reached its spending limit. Such
  a Batch holds back only the steps that have to pay. Everyday steps are sent first, and Batches leave one place free
  (`batch_share`) and go Report by Report (`open_steps` in `repositories/dispatch.py`). A
  request from outside the Batch joins its run only if that costs the Batch nothing more
  (`_refuse_to_spend` in `services/processing.py`). The Batch finishes in the transaction
  that ends its last Processing run.
  Locks are taken in this order: the Report, a step's row, the claims of the lane, services'
  rows, the Batch's row. Whoever holds the last waits for nothing more.
  A transaction that holds a Report's lock is ended by Postgres after standing idle for
  60 s (`IDLE_LIMIT`), so a worker that froze in one holds up the others no longer.
- **Filing and Financial facts.** Two of those steps write to Postgres instead of making
  an artifact (`modules/documents/pipeline/effects.py`): `company_link`
  (`modules/companies/stages/`) files the Report under its Company, and `facts`
  (`modules/facts/stages/`) projects the FOG artifacts into `modules/facts`'s tables,
  served by `modules/facts/router.py`. An Invitee's correction
  (`modules/research/routers/reports.py`) asks for `facts` in its own transaction
  (`modules/facts/requests.py`).

## 7. How to add things

### A route

1. Put the handler in the owning module's `router.py` (or a file under
   `routers/`), with its views in `schemas.py` and any request glue in
   `dependencies.py`. It calls the module's services, never another module's
   internals.
2. Include it in `fdi/api/router.py`: on `v1_router` for `/api/v1/...`, or in
   `include_routers` at the position you want (FastAPI matches in registration
   order: a literal path such as `/jobs/active` must come before `/jobs/{id}`).
3. A route that must combine several modules' data, beyond what one module may
   import, goes in `fdi/api/routers/` (R15.1).
4. Regenerate the snapshots on purpose: `FDI_FREEZE_UPDATE=1 uv run pytest
   tests/unit/architecture -q`; for a `/api/v1` route also
   `python -m fdi.api.openapi > ../frontend/lib/api/v1-openapi.json` and the
   frontend's generated types.

### A pipeline stage

1. Write the stage class in `modules/<m>/stages/<name>.py`, in the module whose
   domain it computes, with `name`, `version`, `deps` and `run(ctx)`; call
   `REGISTRY.register(...)` at the bottom (see `modules/documents/stages/ping.py`).
2. Import it from `modules/<m>/stages/__init__.py`. If the module had no
   stages, import its `stages` package in `fdi/workers/composition.py`.
   A stage whose work is a change in Postgres is an effect: set `effect = True`, write
   through `effect_access(ctx)`, and call its `check_lease` under the Report's lock before
   the first write (see `modules/companies/stages/company_link.py`).
3. Put the pure logic in `modules/<m>/domain/`. Update `stages.json` with the
   freeze update above.

### A console command

1. Put the command body in `modules/<m>/cli.py` (`main(argv)`).
2. Add a thin root `fdi/cli/<name>.py` that calls it, and a line in
   `[project.scripts]` (`fdi-<name> = "fdi.cli.<name>:main"`). A command that
   composes several modules (like `fdi-agent`, `fdi-facts`, `fdi-mirror`) stays whole in
   `fdi/cli/` (R19.1).

### A job kind

Write the handler in the owning module and a `register_job_handlers(registry)`
function, and call it from `_register_job_handlers` in
`fdi/workers/composition.py`. Celery task names never change: a job kind runs
under `fdi.run_job`, or, when its work is an Agent run (like `ask`), under
`fdi.run_agent`.

### An agent tool

Add a `RegisteredTool` (name, description, Pydantic arguments, write class,
allowed specialists, executor, optional gate) to the module that owns the
service it calls: generic read tools in `modules/agents/tools/`, tools that
need research's services in `modules/research/tools/`, and register it in
`modules/research/tools/specialists.py::agent_registry`. Its prompt text, if any,
belongs in the module's `PROMPTS` so `ALL_PROMPTS` (and the llmops registry)
sees it (`tests/unit/test_all_prompts_complete.py` checks this).

### A module

1. Pick its place in the module order: it may use only modules below it.
   Create `fdi/modules/<m>/` with the skeleton above and a lazy `__init__.py`
   (copy `modules/research/__init__.py`).
2. In `backend/.importlinter`: add `fdi.modules.<m>` to `fdi-module-layers`'
   containers; add `fdi.modules.<m>.domain` to `fdi-domain-purity` if it has a
   domain; add `(<m>)` at its place in `fdi-module-order`; add its
   `fdi-public-api-<m>` and `fdi-public-api-<m>-models` pair, listing the
   children it actually has.
3. If it has ORM models, import them in
   `fdi/infrastructure/db/models_registry.py` and add an Alembic revision for
   its tables.
4. Mirror it in the tests: `tests/unit/<m>/`, `tests/integration/<m>/`.

## 8. Tests

```
backend/tests/
├── unit/<module>/          mirrors src/fdi/modules/<module>
├── unit/architecture/      behaviour freeze, fresh-import cycle guard
├── unit/*.py               cross-cutting and older flat tests (config, logging, boundaries, ...)
├── integration/<module>/   needs the Docker stack (postgres, redis, minio)
├── contract/{azure,bge,milvus}/   against the real external services
├── e2e/                    round trips against a running stack
└── harness/                fault-injection plugin
```

Run from `backend/` (see `backend/README.md` for why `--directory`):

```powershell
uv run ruff check .
uv run mypy --strict src
uv run lint-imports --config .importlinter      # unredirected
uv run pytest tests/unit -q                      # includes tests/unit/architecture
uv run pytest tests/integration/<module> -q      # needs the compose stack
```

Some research integration tests still live in `tests/integration/agents/runtime/`
because they share that directory's `conftest.py` fixtures; lifting those into
a shared pytest plugin is an open follow-up (ADR-0027).
