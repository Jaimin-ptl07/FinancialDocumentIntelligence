# Backend Modular Monolith Restructure: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move every file of `backend/src/fdi` from the layer-only tree
(`core/ pipeline/ platform/ api/ workers/`) into `fdi/modules/<module>/` plus
`shared/ infrastructure/ observability/ core/ api/ workers/ cli/`. Behaviour
must not change.

**Architecture:** First, freeze the observable behaviour in characterization
tests: the full route table, the full OpenAPI, the ORM metadata, Celery task
names, console scripts and stage names. Then build a path-map-driven move tool,
and move one module per task. Each move uses `git mv` plus an automatic import
rewrite, extracts that module's slice of the four god files, and switches on
that module's import-linter contracts. Old trees are deleted only when empty.

**Tech Stack:** Python 3.12, uv, FastAPI, SQLAlchemy 2 + Alembic, Celery,
LangGraph, import-linter ≥ 2.13 (grimp), libcst (for the codemod), pytest,
ruff, mypy --strict.

**Spec:** `docs/superpowers/specs/2026-12-08-backend-modular-monolith-design.md`
(the file → module map in it is the source for every move task).

## Amendments after Task 3 (binding)

The rulings R3.1–R3.9 in `.superpowers/sdd/2026-12-08-backend-modular-monolith/rulings-task3.md` and the spec appendix "Measured module order" override the per-task text below where they differ:
- module order: identity → audit → llmops → usage → jobs → documents → companies → facts → retrieval → extraction → agents → research → evaluation;
- the supervisor, graphs, agent registry, verification and specialist tools live in **research**, and conversations live in **agents**;
- every CLI lives in `fdi/cli/` (`[project.scripts]` → `fdi.cli.<name>:main`);
- request deps live below the modules (R3.7).

Task order: 1, 2, 3, 4, 21, 22, 23, 5, then the module tasks in module order (6 identity, 7 audit, 9 llmops, 8 usage, 15 jobs, 10 documents, 11 companies, 12 facts, 14 retrieval, 13 extraction, 16 agents, 17 research, 18 evaluation), then 19 and 20.

## Global Constraints

- Work only in worktree `D:/fdi-restructure`, branch `refactor/modular-monolith`. Never in `D:/FinancialDocumentIntelligence`, where parallel sessions run.
- Zero behaviour change. No logic edits while moving; bugs found → `gh issue create`, not fixes.
- Package name stays `fdi`. No compatibility shims at old paths survive the task that moves a file.
- Celery task names stay `fdi.run_stage`, `fdi.project_facts`, `fdi.run_job`, `fdi.run_agent`. Queue names (`fdi.agent`, …) are unchanged.
- HTTP paths, methods, operation_ids, response models and **route registration order** are unchanged, including unversioned `/jobs`, `/documents`, `/eval`, `/datasets`, `/ping-job`, `/auth/*` and the public router.
- ORM metadata is unchanged (same tables, columns, indexes and constraints). No new Alembic revision.
- All 9 console scripts keep their names (`fdi-admin`, `fdi-mirror`, `fdi-companies`, `fdi-schemas`, `fdi-retrieval`, `fdi-facts`, `fdi-graph`, `fdi-agent`, `fdi-audit`). Only their targets change. `workers/mirror_cli.py` is a cross-store deploy tool with no single owning module, so it goes to `fdi/cli/mirror.py` (Task 19).
- A module's `repository.py`/`repositories/` may import another module's `models` for read-only joins (Option 1). Nothing else may cross into another module except through `fdi.modules.<x>` (its `__init__`) or `fdi.modules.<x>.domain`.
- Files over ~800 lines become a package of the same name.
- Historical ADRs and specs are not rewritten. Code, tests, `pyproject.toml`, `Dockerfile`, `docker/*.yml`, `.importlinter` and `alembic/env.py` are.
- Run `lint-imports` **unredirected** from `backend/`. With stdout redirected it exits 1 for cp1252 reasons, not because a contract broke.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## The gate (run at the end of every task)

`backend/tools/restructure/gate.sh` (created in Task 2) runs, from `backend/`:

```
uv run ruff check . && uv run ruff format --check .
uv run mypy --strict src
uv run lint-imports --config .importlinter
uv run pytest tests/unit -q
uv run pytest tests/unit/architecture -q   # the freeze tests from Task 1
```

Expected: every command exits 0. The task's own "targeted integration" line
lists the integration files to run as well. Those need `docker compose -f
docker/compose.yml -f docker/compose.override.yml up -d` (api 9514,
postgres 9512, redis 9510). The full integration suite (`uv run pytest
tests/integration -q`, ~40 min) runs only where a task says **full**.

## Review Focus

- **Route registration order.** FastAPI matches routes in the order they were added. If an aggregate router mounts modules in a new order, a literal path like `/jobs/active` can end up shadowed by `/jobs/{id}`. The route-table snapshot (Task 1) records order, and a mismatch must fail.
- **String-based module references.** These include `mock.patch("fdi.pipeline.x.y")`, `monkeypatch.setattr("fdi…")`, `"fdi.api.app:app"` in the Dockerfile and Compose, `celery -A fdi.workers.app`, and `[project.scripts]`. The codemod must rewrite these. It must also leave **non-module** `fdi.*` strings alone, such as task names `fdi.run_stage` and queue `fdi.agent`. Task 2 has a test for each case.
- **Import-time side effects that register things.** The stage registry (`from fdi.pipeline import stages`), Celery task discovery (`test_run_stage_task_is_registered_by_worker_boot_discovery`), SQLAlchemy model registration for `Base.metadata`, and the pymilvus `load_dotenv` import side effect. After a move, every registry still sees the same set. The stage-name and metadata freeze tests (Task 1) pin this.
- **ORM models split across files.** Relationships declared by string (`relationship("Document")`) resolve only when every model module has been imported. `fdi/infrastructure/db/models_registry.py` imports them all. Alembic `env.py` and the app/worker boot must import it. The metadata freeze test runs against that registry.
- **The shared virtualenv.** A borrowed `.venv` imports *another* worktree's `fdi`. Every task starts by checking `python -c "import fdi; print(fdi.__file__)"` resolves under `D:/fdi-restructure`. If it doesn't, run `uv sync` in this worktree.

---

### Task 1: Freeze observable behaviour (characterization tests)

**Files:**
- Create: `backend/tests/unit/architecture/__init__.py`
- Create: `backend/tests/unit/architecture/test_behaviour_freeze.py`
- Create: `backend/tests/unit/architecture/snapshots/` (`routes.json`, `openapi_full.json`, `metadata.json`, `stages.json`, `celery_tasks.json`, `console_scripts.json`)
- Delete: `backend/tests/neo4j/` (empty since #135, only `__pycache__`)

**Interfaces:**
- Produces: `tests/unit/architecture/` and its snapshots, which every later task's gate runs. Regenerate with `FDI_FREEZE_UPDATE=1` **only in this task**.

- [ ] **Step 1: Check the worktree's venv.** Run `cd backend && uv sync && uv run python -c "import fdi; print(fdi.__file__)"`. Expected: a path under `D:\fdi-restructure\backend\src\fdi`.
- [ ] **Step 2: Write the six freeze tests.** Each loads a JSON snapshot and compares it with the live value. With `FDI_FREEZE_UPDATE=1`, each writes the snapshot instead. Every test imports the app and modules via the *public entry names* (`fdi.api.app.app`, `fdi.workers.app.app`, …). Each name is resolved through one constant `ENTRY` dict at the top of the file, so later tasks only edit that dict.

```python
def test_route_table_is_unchanged():      # [(sorted methods, path, name, operation_id, response_model repr)] IN REGISTRATION ORDER, from app.routes
def test_full_openapi_is_unchanged():     # app.openapi(), json.dumps(sort_keys=True)
def test_orm_metadata_is_unchanged():     # for t in sorted(Base.metadata.tables): columns (name,type str,nullable,pk,server_default str), indexes, constraints
def test_stage_registry_is_unchanged():   # sorted stage names + each stage's declared deps, from the registry the worker builds
def test_celery_task_names_are_unchanged():  # sorted(n for n in celery_app.tasks if n.startswith("fdi."))
def test_console_scripts_resolve():       # every [project.scripts] target imports and is callable; snapshot = sorted script names
```

- [ ] **Step 3: Generate the snapshots.** Run `FDI_FREEZE_UPDATE=1 uv run pytest tests/unit/architecture -q`, then `uv run pytest tests/unit/architecture -q`. Expected: PASS twice.
- [ ] **Step 4: Prove the route-order test bites.** Temporarily swap two `include_router` lines in `api/app.py` and run. Expected: `test_route_table_is_unchanged` FAILS. Revert the swap.
- [ ] **Step 5: Run the gate** (the Step 1 command list). Expected: green.
- [ ] **Step 6: Commit.** Message: `test(architecture): freeze routes, OpenAPI, ORM metadata, stages, task names, scripts`.

### Task 2: The move tool (path map + codemod + gate script)

**Files:**
- Create: `backend/tools/restructure/pathmap.toml`, which holds `[moves]` of `"old.dotted.module" = "new.dotted.module"`, kept in spec order
- Create: `backend/tools/restructure/restructure.py`
- Create: `backend/tools/restructure/gate.sh`
- Test: `backend/tools/restructure/test_restructure.py` (run with `uv run pytest tools/restructure -q`; not part of `tests/`, deleted in Task 20)
- Modify: `backend/pyproject.toml`, adding `libcst` to the dev dependency group

**Interfaces:**
- Produces:
  - `python tools/restructure/restructure.py apply --only <prefix>` does two things:
    - it `git mv`s every map entry whose *new* path starts with `<prefix>`, creating parent packages with empty `__init__.py`;
    - it rewrites references across `src/ tests/ alembic/ pyproject.toml Dockerfile ../docker/*.yml .importlinter`.
  - `restructure.py check` exits non-zero if any old path from the map is still referenced anywhere in those roots.
  - `restructure.py graph [--uses <module>]` prints module-level import edges (via `grimp`), and with `--uses`, the names other modules import from it.
- Rewrite rules (longest-prefix match over **map keys only**):
  1. `import a.b.c` / `from a.b.c import X`: the dotted module is rewritten.
  2. `from a.b import c`, where `a.b.c` is a map key: becomes `from <new parent> import <new leaf>` (with `as c` if the leaf name changed).
  3. Any string literal or non-Python text token matching `fdi(\.\w+)+` (optionally followed by `:attr` or `.attr`) whose module prefix is a map key: rewritten.
  4. Anything not matching a map key is untouched.

- [ ] **Step 1: Write failing tests** in `test_restructure.py`, using a toy map `{"fdi.pipeline.agent_runs": "fdi.modules.agents.runtime.runs", "fdi.platform.obs.tracing": "fdi.observability.tracing"}`:

```python
def test_rewrites_from_import():          # "from fdi.pipeline.agent_runs import X" -> "from fdi.modules.agents.runtime.runs import X"
def test_rewrites_from_package_import_submodule():  # "from fdi.platform.obs import tracing" -> "from fdi.observability import tracing"
def test_renamed_leaf_gets_alias():       # "from fdi.pipeline import agent_runs" -> "from fdi.modules.agents.runtime import runs as agent_runs"
def test_rewrites_patch_target_string():  # 'patch("fdi.pipeline.agent_runs.now")' -> 'patch("fdi.modules.agents.runtime.runs.now")'
def test_rewrites_entrypoint_text():      # 'fdi-agent = "fdi.pipeline.agent_runs:main"' rewritten
def test_leaves_task_and_queue_names():   # '"fdi.run_stage"', '"fdi.agent"' unchanged
def test_longest_prefix_wins():           # map also has "fdi.pipeline" -> "fdi.x": "fdi.pipeline.agent_runs" uses the longer key
def test_check_reports_leftover_reference():  # check() lists a file still containing "fdi.pipeline.agent_runs"
```

- [ ] **Step 2:** Run `uv run pytest tools/restructure -q`. Expected: FAIL (module not found).
- [ ] **Step 3: Implement `restructure.py`.** Use libcst for `.py` files (rules 1–3 on Import/ImportFrom/SimpleString nodes) and the rule-3 regex for non-Python files. `git mv` goes through `subprocess.run(["git","mv",...], check=True)`. Write `gate.sh` with the gate commands, using `set -euo pipefail`.
- [ ] **Step 4:** Run `uv run pytest tools/restructure -q`. Expected: PASS.
- [ ] **Step 5:** Run the gate. Expected: green.
- [ ] **Step 6: Commit.** Message: `chore(restructure): path-map driven move tool and gate`.

### Task 3: Measure, finalise the map, scaffold, and stage the contracts

**Files:**
- Modify: `backend/tools/restructure/pathmap.toml`, filling in the **complete** map from the spec's "File → module map" and "Resolved after the builder check" sections. Every one of the 244 source files gets a target.
- Create: `docs/architecture/modular-monolith-path-map.md`, generated from `pathmap.toml` and listing old → new for every file
- Modify: the spec, adding an appendix "Measured module order" with the final order and every whole-file move that phase 0 made beyond the map
- Create (empty packages): `src/fdi/modules/{identity,audit,usage,llmops,documents,companies,facts,extraction,retrieval,jobs,agents,research,evaluation}/__init__.py`, `src/fdi/shared/`, `src/fdi/infrastructure/{db,storage,broker,cache,llm,ocr,embeddings}/`, `src/fdi/observability/`, `src/fdi/cli/`
- Modify: `backend/.importlinter`, adding the new top-level names to `exhaustive_ignores` for now. Write the new contracts (spec rules 2–5) as **commented templates** with the final module order, to be switched on per module.

**Interfaces:**
- Produces: the final module order. Later tasks follow it, and Tasks 6–18 are executed in that order if it differs from the numbering below.

- [ ] **Step 1:** Write every map entry. Name rules:
  - drop the module prefix from the file name (`agent_runs.py` → `agents/runtime/runs.py`, `research_reports.py` → `research/services/reports.py`);
  - `core/x.py` → `modules/<m>/domain/x.py`;
  - `pipeline/x.py` → `modules/<m>/service.py`, or `services/x.py` if the module has more than one;
  - `platform/db/<m>_repository.py` → `modules/<m>/repository.py`;
  - `api/v1/x.py` → `modules/<m>/router.py` (or `routers/x.py`);
  - `workers/x_cli.py` and `platform/admin_cli.py` → `fdi/cli/<name>.py` (R3.7: CLIs are entrypoints, not module code);
  - `pipeline/stages/x.py` → `modules/<m>/stages/x.py`.
- [ ] **Step 2:** Run `uv run python tools/restructure/restructure.py graph` with the map applied *virtually*: it maps each import edge through `pathmap.toml` and aggregates by module. Expected output: a module × module edge list, plus any cycles.
- [ ] **Step 3:** Remove every cycle except the two the spec breaks by registration (jobs ↔ evaluation/llmops, `candidates/uppercase` → evaluation). Do this by moving whole files to the module whose domain they compute, or by moving pure types down to the lower module or to `shared/`. Re-run Step 2 until those two are the only cycles. Record each change in the spec appendix.
- [ ] **Step 4:** Write the scaffold packages and the staged `.importlinter`.
- [ ] **Step 5:** Run the gate, plus `uv run python tools/restructure/restructure.py check`. Expected: green. `check` lists only old paths that are still live, which is expected at this point.
- [ ] **Step 6: Commit.** Message: `chore(restructure): complete path map, measured module order, scaffold`.

### Task 4: Jobs become a generic runner (R3.2)

Binding rulings: `.superpowers/sdd/2026-12-08-backend-modular-monolith/rulings-task3.md` (R3.2, R3.6). The spec appendix "Measured module order" lists the edges this removes.

**Files:**
- Modify: `src/fdi/pipeline/jobs.py`. **Every** job kind (ask, extract, extraction, factsheet, eval, llm_eval, research_report, plus any other found there) registers a handler. jobs no longer imports any kind's module.
- Modify: `JobServices` leaves jobs. Each kind's handler receives its own dependencies, built by `workers/composition.py` (and `api/app.py` where the API builds them).
- Modify: `src/fdi/pipeline/outbox.py`. The stale sweep runs registered per-topic sweepers, and the agent-run sweep is registered by the agents code. Apply the same treatment to `candidates/uppercase` → evaluation.
- Move by hand: `api/limits` counting via `JobRepository` → stays callable from where it is now (the pathmap moves the file to `jobs.limits` in Task 15).
- Test: `tests/unit/test_job_handler_registry.py`, `tests/unit/test_outbox_sweep_registry.py`

**Interfaces:**
- Produces (in `fdi/pipeline/jobs.py`):
  - `class JobHandlerRegistry` with `register(kind: str, handler) -> None` (raises `ValueError` on a duplicate) and `get(kind: str)` (raises the same exception type and message as today for an unknown kind);
  - each owning module exposes `register_job_handlers(registry) -> None`.

  The handler signature is whatever the current dispatch calls today (Ruling 2).
- Produces (in `fdi/pipeline/outbox.py`): `register_stale_sweeper(topic: str, sweeper) -> None`.
- **Behaviour-preserving**: job kinds, payloads, results, unknown-kind errors, sweep order and timing are identical.

- [ ] **Step 1:** Write the failing tests:
  - `test_registry_rejects_duplicate_kind`;
  - `test_unknown_kind_raises_same_error_as_before`, asserting the exact type and message read from today's code;
  - `test_boot_registers_all_current_kinds`, where the set of kinds is hard-coded from today's `jobs.py`;
  - `test_stale_sweep_runs_registered_sweepers_in_registration_order`;
  - `test_boot_registers_agent_run_sweeper`.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement the registries and wiring. jobs/outbox import no kind-owning module.
- [ ] **Step 4:** Run the gate. Targeted integration: `tests/integration/test_jobs*.py`, `test_outbox*.py`, `test_llm_eval*.py`, `test_eval*.py`, `test_research_report*.py` and `test_agent_run*.py` (whichever exist). Re-run `restructure.py graph`. Expected: no jobs-family cycle remains.
- [ ] **Step 5: Commit.** Message: `refactor(jobs): job kinds and outbox sweeps register instead of being imported`.

### Task 21: Prompt catalogue by registration; llmops/usage splits (R3.3, R3.6). Execute after Task 4, before Task 5.

**Files:**
- Modify: `src/fdi/pipeline/llm_registry.py`. `seed_registry`, `fallback_versions` and `code_versions` take the prompt catalogue as a parameter, and nothing imports `agent_prompts.ALL_PROMPTS` from llmops code.
- Modify: `src/fdi/pipeline/agent_prompts.py`. `ALL_PROMPTS` is built by composition from per-module contributions, and each module exposes `PROMPTS`.
- Modify: `src/fdi/workers/composition.py`, `src/fdi/api/app.py` and `src/fdi/workers/agent_cli.py` (seed command) to pass the catalogue. Update the ~10 test call sites.
- Modify: `src/fdi/api/v1/llm_registry.py`. Its two eval endpoints (`POST /{kind}/{name}/draft/eval`, `GET .../estimate`) move to a new `src/fdi/api/v1/llm_registry_eval.py` router, included at **exactly** their original positions. `record_llm_usage` moves from `RegistryRepository` to the usage repository (still `platform/db/usage_cost.py` until Task 8).

- [ ] **Step 1:** Write the failing test `test_seed_registry_uses_the_catalogue_it_is_given`, which passes a two-prompt fake catalogue and asserts only those prompts are seeded.
- [ ] **Step 2:** Implement.
- [ ] **Step 3:** Run the gate. The route-table freeze must be unchanged, which proves the eval routes kept their positions. Targeted integration: `test_llm_registry*.py`, `test_llm_eval*.py`.
- [ ] **Step 4: Commit.** Message: `refactor(llmops): inject the prompt catalogue; eval routes and usage writes leave the registry`.

### Task 22: Report-erase hooks (R3.4) and facts' extraction reads (R3.5). Execute after Task 21.

**Files:**
- Modify: `src/fdi/pipeline/filings.py`, adding `register_erase_hook(hook) -> None`. Erasing a report runs the registered hooks **in today's call order**: the vector delete (registered by retrieval wiring), then `rebuild_after_erase` (registered by facts wiring). Remove the direct imports.
- Modify: `src/fdi/pipeline/financial_facts.py`. The reviewed-extracted-value queries (`FieldRead`, `ValueReview`, `ExtractionField`, `authoritative_read`) move into a facts-side repository function. The function stays in `platform/db/` until Task 12 moves it to `facts/repository.py`.
- Test: `tests/unit/test_filings_erase_hooks.py`, with `test_erase_runs_hooks_in_registration_order` and `test_boot_registers_vector_then_facts_hooks`.

- [ ] **Step 1:** Write the failing tests. **Step 2:** Implement. **Step 3:** Run the gate. Targeted integration: `test_filings*.py`, `test_companies*.py` (erase), `test_financial_facts*.py`. **Step 4: Commit.** Message: `refactor(companies,facts): erase hooks and facts-owned extraction reads`.

### Task 23: Pure-item moves and request deps (R3.7, R3.8). Execute after Task 22, before Task 5.

**Files:**
- Move by hand, updating every importer:
  - `json_object` (`core/agent_plan`) → `core/llm_call.py`, which goes to shared.llm;
  - `chat_reply`, `effective_model`, `call_usage` (`platform/agent`) → `platform/model_policy.py`;
  - `require_meta` (`pipeline/agent`) → `core/llm_call.py`;
  - `read_artifact` (`pipeline/crossdoc`) → the documents-bound module the spec appendix names;
  - `LLM_EVAL_JOB` (`pipeline/agent_runs`) → `core/llm_gate.py`;
  - `core/evidence` keeps its file, which the path map sends to `facts.domain.evidence`.
- Split by hand: `api/deps.py`. `CurrentUserDep` and the auth gate → `api/auth.py` (bound for identity). The DB session dep → `platform/db/engine.py` (bound for infrastructure.db). Store/client deps → the files the spec appendix names. `api/deps.py` keeps composition glue only.

- [ ] **Step 1:** Make the moves. These are pure moves with no logic change. **Step 2:** Run the gate and `restructure.py graph`. Expected: the only residual module edges are those the per-module recipe resolves (god-file slices), as listed in the spec appendix. **Step 3: Commit.** Message: `refactor: move shared pure helpers and request deps below the modules`.

### Task 5: Shared kernel, infrastructure, observability

**Files:** every map entry whose target starts with `fdi.shared`, `fdi.infrastructure` or `fdi.observability`. These are the spec's "shared kernel and infrastructure" list, minus the adapters the builder check reassigned to modules. Also:
- Create: `src/fdi/infrastructure/db/base.py`, moving `Base` (and its `MetaData`/naming convention) out of `platform/db/models.py`. `models.py` imports `Base` from it.
- Create: `src/fdi/infrastructure/db/models_registry.py`, which imports every module that defines ORM classes. For now that is just `fdi.platform.db.models`, and each later task adds its module's `models`.
- Modify: `alembic/env.py`, `Base` import → `fdi.infrastructure.db.base`, and `import fdi.infrastructure.db.models_registry  # noqa: F401`
- Modify: the freeze test `ENTRY` dict, if any entry name moved
- Move: `tests/azure/`, `tests/bge/`, `tests/milvus/` → `tests/contract/{azure,bge,milvus}/` (`git mv`; CI references none of these paths)

`platform/config.py`, `platform/security.py` and `platform/obs/logging.py` do **not** move here. They go to `fdi/core/` in Task 19, once the old `core/` is empty.

- [ ] **Step 1:** Run `uv run python tools/restructure/restructure.py apply --only fdi.shared`, then `--only fdi.infrastructure`, then `--only fdi.observability`.
- [ ] **Step 2:** Do the `Base` split and the registry by hand (in the files above).
- [ ] **Step 3:** In `.importlinter`, turn on spec rule 3 (purity) for `fdi.shared`, and declare `infrastructure | observability` and `shared` as layers. Old layers stay for the not-yet-moved trees, with `exhaustive_ignores` updated.
- [ ] **Step 4:** Run the gate. Then run the **full** integration suite and `uv run alembic check` against compose Postgres. Expected: all green, and alembic prints `No new upgrade operations detected.`
- [ ] **Step 5: Commit.** Message: `refactor: move shared kernel, infrastructure, observability`.

### The module-move recipe (Tasks 6–18 each apply it to one module)

For module `<m>`, with `<M>` = `fdi.modules.<m>`:

1. **Move.** Run `restructure.py apply --only <M>`, then `restructure.py check`. The second must list none of `<m>`'s old paths.
2. **Models slice.** Cut `<m>`'s ORM classes out of `fdi/platform/db/models.py` into `<M>/models.py`, importing `Base` from `fdi.infrastructure.db.base`. Add `<M>.models` to `models_registry.py`. Relationships to other modules' classes stay string-based.
3. **Repository slice.** Cut `<m>`'s repository classes out of `fdi/platform/db/repository.py` into `<M>/repository.py`, or into `repositories/` if over ~800 lines. Cross-module joins import the other module's `models` (Option 1).
4. **Routes + schemas slice.** Cut `<m>`'s handlers out of `fdi/api/routes.py` into `<M>/router.py`, as a router with the **same prefix and tags**. Cut its Pydantic models out of `fdi/api/schemas.py` into `<M>/schemas.py`. In `api/app.py` (later `fdi/api/router.py`), include the new router **at the exact position** its routes occupied before. If a module's routes were interleaved with others', the module gets several routers included at their original positions. The route-table freeze test is the judge.
5. **Split large files.** Any file in `<M>` over ~800 lines becomes a package. Split it along the seams named in the task, and re-export nothing (importers point at the new submodules via the map).
6. **Public API.** `restructure.py graph --uses <m>` lists the names other modules import. Write `<M>/__init__.py` with exactly those names in `__all__`, and repoint those importers to `from fdi.modules.<m> import X` (or `.domain`).
7. **Tests.** `git mv` each `tests/unit/test_*.py` / `tests/integration/test_*.py` whose subject is in `<m>` to `tests/unit/<m>/` / `tests/integration/<m>/`, with an `__init__.py`. Shared fixtures stay in the root `conftest.py`.
8. **Contracts.** Uncomment `<m>`'s entries in the staged spec-rule-2 (in-module layers), rule-3 (domain purity) and rule-5 (public API) contracts, and add `<M>` to the rule-4 module-order contract. Remove anything about `<m>` from `exhaustive_ignores`.
9. **Gate + targeted integration.** Run the integration files under `tests/integration/<m>/`. Expected: green, freeze tests unchanged.
10. **Commit.** Message: `refactor(<m>): move into fdi.modules.<m>`.

### Task 6: identity
Map: `pl/admin_cli` → `cli.py`, `api/auth` → `routers/auth.py`, `p/workspaces` → `service.py`, `db/workspace_repository` → `repository.py`, `v1/workspaces` → `routers/workspaces.py`, plus the invitee/token/workspace slices. `fdi-admin` → `fdi.modules.identity.cli:main`. `auth_router` stays mounted first. Apply the recipe.

### Task 7: audit
Map per spec. `api/audit` (the route→event table) → `audit/route_events.py`. `fdi-audit` → `fdi.modules.audit.cli:main`. The integration conftest's audit-events-match-HTTP check must stay green. Apply the recipe.

### Task 8: usage
Map per spec: `p/spend` → `service.py`, `pl/ratelimit` → `infrastructure/redis_counters.py`, `api/limits` → `limits.py`, `db/usage_cost` → `repository.py`, `v1/usage` → `router.py`. Apply the recipe.

### Task 9: llmops
Map per spec, plus `langfuse_api` → `infrastructure/langfuse_api.py`. Split `p/llm_registry` (1,549 lines) into `services/{prompts,models,releases,cache}.py`, and `p/llm_eval` (1,249) into `services/eval_job.py` + `services/eval_scoring.py`, along their existing section boundaries. Registers its eval job kind (Task 4). Apply the recipe.

### Task 10: documents
Map per spec. The stage framework goes to `documents/pipeline/{stage,run,registry,resolver}.py` and `documents/pipeline/candidates/`. The semantic client goes to `infrastructure/azure_semantic.py`, and the `p/semantic` seam to `ports.py`. Stages go to `documents/stages/` (minus those Task 3 reassigned). The stage-registry freeze test is the key check here. Apply the recipe.

### Task 11: companies
Map per spec. Split `p/companies` (1,027 lines) into `services/{registry,reports,resolution}.py`. `stages/issuer` → `companies/stages/issuer.py`. `fdi-companies` → `fdi.modules.companies.cli:main`. Apply the recipe.

### Task 12: facts
Map per spec: `domain/fog/` for the FOG/mapping files, and `domain/` for facts/derivation/validation/etc. `fog_*` stages → `facts/stages/`. `fdi-facts` → `fdi.modules.facts.cli:main`. The `fdi.project_facts` task body → `facts/tasks.py`. Apply the recipe.

### Task 13: extraction
Map per spec. `pl/extractor` → `infrastructure/azure_extractor.py`. Split `p/extraction_runs` (1,205) into `services/{runs,values,review}.py`, and `p/extractor` (1,114) into `services/extractor/{orchestrator,prompting,batching}.py` along its sections. `fdi-schemas` → `…extraction.cli:main`. Apply the recipe.

### Task 14: retrieval
Map per spec. `pl/vectorstore` → `infrastructure/milvus.py`, `pl/graphstore` → `infrastructure/postgres_graph.py`. The seams go to `ports.py`. Split `p/retrieval_service` (1,139) into `services/{hybrid,evidence,graph}.py`. Stages reassigned in Task 3 go to `retrieval/stages/`. `fdi-retrieval`/`fdi-graph` → `…retrieval.cli:main_retrieval` / `main_graph` (two functions, same names). Apply the recipe.

### Task 15: jobs
Map per spec: `p/jobs`, `p/dispatch`, `p/outbox`, `p/leases` → `service.py`/`outbox.py`/`dispatch.py`/`leases.py`. `api/job_submit` → `submission.py`. The `/jobs` routes keep their position. The `fdi.run_job` body → `jobs/tasks.py`. Apply the recipe.

### Task 16: agents
Map per spec into `domain/`, `runtime/`, `supervisor/`, `tools/`, `prompts/` and `ports.py`:
- `pl/agent` → `infrastructure/azure_agent.py`
- `pl/checkpoint` → `infrastructure/checkpointer.py`
- `model_policy`'s agent-specific parts stay with the transport policy in `fdi/infrastructure/llm/` unless Task 3 measured otherwise

Split `p/supervisor` (1,406 lines) into `supervisor/{graph,plan,delegate,verify,answer,record}.py`, one file per graph node plus graph assembly, and split `p/agent_runs` (1,053) into `runtime/{runs,execution,events}.py`. The `fdi.run_agent` body → `agents/tasks.py`. `fdi-agent` → `…agents.cli:main`. Targeted integration: everything under `tests/integration/agents/`. Before merging, note in the PR that in-flight LangGraph checkpoints should be drained. Apply the recipe.

### Task 17: research
Map per spec: `services/{sessions,reports,conversations,chat}.py`, and routers for research, reports and conversations. Research-agent tools reassigned in Task 3 land here. Apply the recipe.

### Task 18: evaluation
Map per spec. `p/dataset_store` → `datasets.py`. Registers its job kinds and candidates (Task 4). `/eval` and `/datasets` keep their positions. Apply the recipe.

### Task 19: Entrypoints, new `fdi/core`, delete the old trees

**Files:**
- Move: `api/app.py` → `fdi/main.py` (`create_app`, `app`) + `fdi/lifespan.py` (lifespan only). `api/deps.py` → `api/dependencies.py`. `api/v1/__init__.py`'s `v1_router` and whatever remains of `routes.py`'s inclusion order go to `api/router.py`.
- Move: `platform/config.py` → `core/config.py`, `platform/security.py` → `core/security.py`, `platform/obs/logging.py` → `core/logging.py`. Create `core/exceptions.py` holding the base error types the problem+json handler already uses. This is a move, not a new hierarchy.
- Move: the bodies of `workers/tasks.py` are already in modules. `workers/tasks.py` keeps only the four pinned `@app.task(name=...)` shims. `[project.scripts]` points straight at `fdi.modules.<m>.cli:<fn>` for module-owned commands, and `fdi-mirror` points at `fdi.cli.mirror:main`. `fdi/cli/` holds only cross-module tools.
- Delete: `src/fdi/{core(old),pipeline,platform,api/routes.py,api/schemas.py,api/v1}`. They must be empty or hold only `__init__.py`.
- Modify: the `Dockerfile` CMD → `fdi.main:app`; Compose; the `ENTRY` dict.
- Modify: `.importlinter`. Remove the old `fdi-layers` and `core-no-langgraph` contracts, and `exhaustive_ignores` is now empty. The final contracts are spec rules 1–5, with the `fdi.main -> fdi.workers.tasks` exemption named in full. Re-run Task 3's leak experiment: temporarily import `fdi.workers.tasks` from a router. Expected: `lint-imports` exits 1.

- [ ] **Step 1:** Run `restructure.py apply` for the remaining entries, then `restructure.py check`. Expected: zero leftovers.
- [ ] **Step 2:** Do the hand moves above and delete the empty trees.
- [ ] **Step 3:** Run the gate, the **full** integration suite, `alembic check`, `docker compose … build api worker`, and a boot smoke: `curl -s localhost:9514/health` returns 200. Also run the frontend `pnpm run check:api` (OpenAPI drift). Expected: all green.
- [ ] **Step 4: Commit.** Message: `refactor: entrypoints and core; remove the layer-only trees`.

### Task 20: Docs and cleanup

**Files:**
- Create: `docs/adr/0027-modular-monolith-by-business-module.md` (context, decision, Option 1 reads, consequences)
- Modify: `backend/README.md` and `docs/technical/*` architecture pages, adding the new tree and "where to find X" for each module, with the agentic-research trace path spelled out (`research/router.py` → `agents/supervisor/graph.py` → `agents/tools/…` → `retrieval`/`facts`)
- Modify: `CLAUDE.md`/`AGENTS.md` (repo-tracked only), pointing to the new layout
- Delete: `backend/tools/restructure/` (the path map survives as `docs/architecture/modular-monolith-path-map.md`)

- [ ] **Step 1:** Write the docs.
- [ ] **Step 2:** Run the gate. Expected: green.
- [ ] **Step 3: Commit.** Message: `docs: ADR-0027 and architecture guide for the modular monolith`.

## Delivery

PR boundaries (stacked, each green on its own, opened in order, never merged by the agent):

| PR | Tasks |
|---|---|
| 0 | Tasks 1–4 |
| 1 | Task 5 |
| 2 | Tasks 6–9 |
| 3 | Task 10 |
| 4 | Tasks 11–12 |
| 5 | Tasks 13–14 |
| 6 | Tasks 15–18 |
| 7 | Tasks 19–20 |

Pushing and opening PRs needs the owner's go-ahead at execution time.
