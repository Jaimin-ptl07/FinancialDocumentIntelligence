# Modular-monolith restructure: rulings register

The 2026-12 restructure of `backend/src/fdi` into business modules
([ADR-0027](../adr/0027-modular-monolith-by-business-module.md), guide:
[modular-monolith.md](modular-monolith.md)) was executed as a numbered plan
([plan](../superpowers/plans/2026-12-08-backend-modular-monolith.md),
[spec](../superpowers/specs/2026-12-08-backend-modular-monolith-design.md)).
Whenever the plan did not settle a question, a **ruling** decided it. Code
comments, tests, `backend/.importlinter`, the guide, the ADR and the spec cite
those rulings by id ("R11.1", "Ruling 7"). This file defines every one of them,
so a citation always resolves without the working notes the restructure kept
outside the repository.

How to read an id:

- **Ruling 1 … Ruling 7** were made before or during the first tasks, about the
  restructure's own tooling and gate.
- **R*T*.*n*** is the *n*-th ruling made while executing plan **Task *T***
  (Task numbers are the plan's; the plan ran them in the order
  1, 2, 3, 4, 21, 22, 23, 5, 6, 7, 9, 8, 15, 10, 11, 12, 14, 13, 16, 17, 18, 19, 20).
  A letter in parentheses, as in R19.3(f), is one part of a multi-part ruling.
- **RF.1** was made after the final whole-branch review.
- **Not rulings:** bare **R1 … R7** without a dot (for example "registry R2",
  "R4 final review M3", "R5 Task 5.3") name the slices of the LLMOps Phase 2
  model/prompt registry (GitHub #117–#123), which predate the restructure.
  "Rule 1 … Rule 5" are the five import-linter rule families described in the
  guide, §3.

Each entry gives the decision, why it was made, what it costs if it proves
wrong, and the task it came from.

## Tooling and gate rulings

**Ruling 1** (pre-flight, for Task 3). The move tool's `graph` command mapped
every measured import edge through the path map before grouping by module, so
the module graph could be measured as if the move had already happened; an
`--actual` flag showed the raw tree.
*Why:* Task 3 had to measure the end state before moving anything.
*Cost if wrong:* re-running Task 3. (The tool was deleted in Task 20.)

**Ruling 2** (pre-flight, for Task 4). Job handlers take exactly the context and
arguments the old job dispatcher passed; the plan's `JobContext` was only a
placeholder name.
*Why:* the spec forbids behaviour change, so no new handler signature.
*Cost if wrong:* a signature rename.

**Ruling 3** (pre-flight, for Task 14). `fdi-retrieval` and `fdi-graph` would point
at `main_retrieval` / `main_graph` in the retrieval module's CLI.
*Why:* only the console-script names are frozen, not their targets.
*Superseded* by R3.7 and then R19.1 (thin roots in `fdi/cli/`).

**Ruling 4** (pre-flight, the gate). The gate exports `PYTHONUTF8=1
PYTHONIOENCODING=utf-8` before `lint-imports` and trusts its exit code.
*Why:* on Windows `lint-imports` exits 1 when its stdout is redirected (a
cp1252 encoding failure in its rich output), not because a contract broke.
Run it unredirected from `backend/`.
*Cost if wrong:* none.

**Ruling 5** (pre-flight, Task 3). The move tool's `check` (old paths still
referenced) was informational in Task 3; from Task 6 on it had to report none of
the moved module's old paths.
*Why:* Task 3 measured before anything moved.
*Cost if wrong:* none.

**Ruling 6** (Task 1). The gate does not run `ruff format --check`.
*Why:* it fails at the restructure's base on hundreds of files (line endings
and legacy formatting), and CI runs only `ruff check .`. Formatting of moved
code is tidied by hand, never by a mass reformat.
*Cost if wrong:* none (matches CI).

**Ruling 7** (Task 2). The full-OpenAPI freeze snapshot masks Python module
paths (`fdi.x.y` → `fdi.<module>`) before comparing, because three endpoint
docstrings in it name module paths that a legitimate move rewrites.
*Why:* a docstring path is not behaviour; everything else in the document stays
byte-compared. FastAPI's duplicate component names use `__`, not `.`, so the
mask cannot hide a component-name change.
*Cost if wrong:* a docstring path change goes unnoticed (harmless).

## Task 3: the measured map and module order

**R3.1** agents ↔ research split.
*Decision:* `agents` is the generic agent runtime: runs and their lifecycle, the
tool registry and generic tools, prompts, the model-client port and adapter,
the checkpointer, the claims/answer-policy domain, and conversations' rules and
storage. `research` is the agentic-research application on top of it: the
supervisor graph (`research/supervisor/`, split by concern), the graph
catalogue, the specialists' registry, verification, specialist tools that use
research, research sessions and reports, and the conversation services/routes.
*Why:* no logic change; "research uses the agent runtime" is the clean
dependency direction, and the research trace gets one home.
*Cost if wrong:* files move again between two modules.

**R3.2** jobs sits low in the module order.
*Decision:* every job kind registers its handler with jobs; `JobServices` (typed
with other modules' ports) leaves jobs, and each module's handler gets its own
dependencies at composition; the outbox stale-sweep calls sweepers registered
per topic (agents registers its run sweep). Kinds, payloads and task names stay
identical.
*Why:* jobs was importing every module's handlers; registration removes those
upward edges without changing what runs.
*Cost if wrong:* extra wiring tasks (the plan's Task 4).

**R3.3** llmops sits low; its upward edges are broken by injection.
*Decision:* the prompt catalogue is injected: `seed_registry`,
`fallback_versions` and `code_versions` take it, each module contributes its
`PROMPTS`, and the composition root builds `ALL_PROMPTS`. `llm_eval` moves to
evaluation. The llmops router's two eval endpoints move to an evaluation router
included at their original position. `record_llm_usage` moves to usage.
*Why:* llmops must not import every module's prompts or the evaluation runner.
*Cost if wrong:* about ten test call sites change back.

**R3.4** Report erase fan-out by hooks.
*Decision:* companies owns filings and a `ReportEraseHook` registry
(`register_erase_hook`); retrieval (vector delete) and facts (rebuild after
erase) register hooks at boot, in exactly the old call order.
*Why:* companies sits below retrieval and facts and may not call them.
*Cost if wrong:* a wiring task.

**R3.5** facts' reviewed-value reads of extraction's tables move into facts'
repository as an Option-1 read join.
*Why:* only a repository may read another module's tables.
*Cost if wrong:* small.

**R3.6** usage.
*Decision:* `api/limits` becomes `jobs.limits`; spend's joins on agent runs and
API jobs move into usage's repository (Option 1); `record_llm_usage` moves to
usage (as R3.3).
*Why:* the same rules as R3.3/R3.5.
*Cost if wrong:* small.

**R3.7** The entrypoint layer, and where request-scoped dependencies live.
*Decision:* every console-script module lives in `fdi/cli/` (not in modules).
Rule 1 becomes `cli` > `api | workers` > `modules` > `infrastructure |
observability` > `core | shared`; a CLI may import worker tasks to enqueue.
`CurrentUserDep` and the auth gate are exported by identity's public API; the DB
session dependency lives in `fdi.infrastructure.db`; store/client dependencies
live in their owning module's `dependencies.py`; `fdi/api` keeps only app
composition. Supersedes Ruling 3.
*Why:* console scripts and request plumbing compose several modules, so they
belong above or below the modules, not inside one.
*Cost if wrong:* none measured. (Later refined by R19.1.)

**R3.8** Pure function and constant moves.
*Decision:* the measured residual edges that were only a shared pure helper or
constant are cut by moving it down, as hand edits in the decoupling tasks:
`json_object` → `shared.llm`; `chat_reply` / `effective_model` / `call_usage` →
`infrastructure.llm`; `require_meta` → `shared.llm.call`; `LLM_EVAL_JOB` →
llmops' domain; `read_artifact` → documents; `core/evidence` → facts' domain.
*Why:* a helper in the wrong module was the only reason for an upward import.
*Cost if wrong:* small moves back.

**R3.9** Accepted whole-file deviations from the spec's file → module map, and
the measured module order.
*Decision:* workspaces → companies; the old audit summaries →
`audit.repositories.log`; db notify → `agents.infrastructure.notify`; unified
OCR roles → `documents.domain.unified`; note/statement index stages →
`facts.stages`; chunks/index/graph-load/embedding stages → `retrieval.stages`;
entities → retrieval; the Langfuse API client → `agents.infrastructure`. Module
order, lowest first: identity → audit → llmops → usage → jobs → documents →
companies → facts → retrieval → extraction → agents → research → evaluation.
*Why:* each file follows the types it imports; the order is the measured graph.
*Cost if wrong:* the named files move.

**R3.10** The llmops router's `_items_done` count of `api_job` rows moves into
llmops' repository as an Option-1 read join.
*Why:* a router may not query another module's table.
*Cost if wrong:* none.

**R3.11** Names adopted from the Task 3 review: `keys` →
`documents.domain.keys`; `api/audit` → `audit.dependencies`; `dataset_store` →
`evaluation.repositories.datasets`; the specialist registry →
`research.tools.specialists`; research chat rules →
`agents.domain.conversations`; `api/auth` is split by hand (request deps →
`identity.dependencies`, login/token routes → identity's router); no
`infrastructure/cache/` package (the Redis counters live in
`usage.infrastructure.redis_counters`).
*Why:* every later task inherits these names, so they were fixed once.
*Cost if wrong:* renames.

## Module tasks (6–18)

**R6.1** (Task 6) The boundary tests' "modules above this one" set includes the
targets of every planned move, not only the modules already moved.
*Why:* otherwise a boundary test passes vacuously for code not yet moved.
*Cost if wrong:* none.

**R9.1** (Task 9) A helper used across files inside a module is public within
it: drop the leading underscore (for example llmops' gate helpers), and do
small adjacent clean-ups in the same round.
*Why:* a leading underscore tells the reader "file-local"; cleanliness is the
owner's goal.
*Cost if wrong:* trivial. (RF.1 applies the same rule branch-wide.)

**R10.1** (Task 10) Cross-module **writes** never use another module's ORM
classes; they go through the owner's public repository or service, with
identical statements, in the same session and order (for example
`UsageRepository.record_ocr_usage`, `delete_for_document`). Option 1 covers
reads only. Enforced for documents → usage by the `documents-no-usage-models`
contract.
*Why:* the owner of a table must own every write to it; the R3.3 precedent.
*Cost if wrong:* trivial to inline back.

**R11.1** (Task 11; binding for Tasks 11–18) Row-type use.
*Decision:* a module may name another module's ORM row class only as a type
(annotations, `isinstance`, attribute reads) for rows the owner's public
repository or service returned: no queries, construction or mutation. It is
granted per importing file as a named `allowed_importers` entry on the owner's
`-models` contract, each with the comment "row-type use (R11.1): <class>; no
queries". Enums and value types defined beside the ORM are exported through the
owner's public API instead.
*Why:* zero behaviour change forbids converting rows to DTOs now; named
per-file entries keep every leak auditable; exporting ORM classes publicly would
invite queries everywhere.
*Cost if wrong:* a later DTO pass removes the entries one by one.

**R11.2** (Task 11) `POST /entities/resolve` moves to a companies router. The
old single router is split around it (search routes before, timeline …
analytics after), so registration order is unchanged; its schemas move to
`companies/schemas.py`.
*Why:* its body needs only companies and lower modules.
*Cost if wrong:* one router move.

**R11.3** (Task 11) Router helpers that another module uses (views, mappers,
`refused`) leave the router; nothing imports from a router. *Amended by R11.5*
(they go to `presenters.py`).
*Why:* routers are the top layer; importing one drags its whole route tree.
*Cost if wrong:* a file move.

**R11.4** (Task 11) Keep OpenAPI component names by pinning `__module__` on the
twin classes (companies' and research's `ReportOut` / `ReportListOut`) for the
whole restructure. Renaming them to unique names and regenerating the frontend
types is a separate, deliberate follow-up (ADR-0027).
*Why:* zero behaviour change includes the OpenAPI document and the frontend's
generated types; the wire JSON is unaffected either way.
*Cost if wrong:* a one-line removal plus a regeneration.

**R11.5** (Task 11, amends R11.3) Response mappers and presenters (views built
from service objects, the `refused` helper) live in an optional `presenters.py`
layer beside `dependencies.py` (rule 2: `(dependencies) : (presenters)`), and
are exported through the module's `__init__`. `dependencies.py` holds FastAPI
request dependencies only.
*Why:* schemas sit below services and cannot import them; dependencies are for
request glue.
*Cost if wrong:* a file rename.

**R12.1** (Task 12, amends R15.4) The lazy PEP 562 `__init__` is the default
template for every module package: `_EXPORTS` maps each public name to its
defining module, `__getattr__` loads on first use, and a `TYPE_CHECKING` block
keeps mypy and IDE navigation. The eager ones were converted in Task 19.
*Why:* importing a module's pure domain must stay light and must not register
stages as a side effect; a uniform template; fewer partial-initialisation
cycles.
*Cost if wrong:* each `__init__` converts back mechanically.

**R13.1** (Task 13) SQLAlchemy orders inserts within one flush partly by model
registration, which follows the module a model lives in. Every later task that
moved models checked each foreign-key pair without a `relationship()` whose
order flipped, and confirmed no such pair is inserted in the same flush.
*Why:* moving a model file can reorder inserts silently.
*Cost if wrong:* one extra check per model move.

**R14.1** (Task 14) `retrieval/services/unified.py` stays at 851 lines (the
`RetrievalService` class alone is 687); likewise `SupervisorGraph` (1,144 lines)
in Task 17.
*Why:* splitting a class needs mixins or a redesign, a structural change, not a
move.
*Cost if wrong:* a later class split, with no behaviour impact.

**R15.1** (Task 15) `GET /jobs` goes to jobs' router; `GET /jobs/{id}` and
`GET /jobs/{id}/result`, which read several modules, stay at app level as the
composition router `fdi/api/routers/job_results.py`, split at the same spot so
the order is unchanged. Routes that combine several modules live in
`fdi/api/routers/`.
*Why:* no new mechanism and no behaviour risk (a per-kind result-validator
registry would have to be filled in the API process too); api sits above the
modules.
*Cost if wrong:* one file moves to a registry later.

**R15.2** (Task 15) No module has a `tasks.py`. The Celery task `fdi.run_job`
(and the other three) and their service wiring stay in `fdi/workers/tasks.py`;
jobs owns `execute_job`.
*Why:* a module-side task would need an injection seam only to move a few lines
of glue; workers is the composition root.
*Cost if wrong:* a small move later.

**R15.3** (Task 15) `GET /jobs/{job_id}/usage` stays with documents' costing
routes, which share its helpers.
*Why:* agreed with the implementer.
*Cost if wrong:* none.

**R15.4** (Task 15, amended by R12.1) A lazy PEP 562 `__init__` (with a docstring
saying why and a `TYPE_CHECKING` import block) for a module whose models a lower
module's repository reads; a unit test imports every module package and every
repository in a fresh interpreter (the cycle guard,
`tests/unit/architecture/test_fresh_import_cycles.py`), and checks that a lazy
`__init__`'s `TYPE_CHECKING` names, `_EXPORTS` and `__all__` agree.
*Why:* Option-1 reads of a higher module's models otherwise run that module's
`__init__` and services mid-import ("partially initialized module").
*Cost if wrong:* converting an `__init__` back is mechanical.

**R17.1** (Task 17) research constructs agents' `AgentToolInvocationRow` only to
pass it to agents' public `RunContext.record_tool_call`; this is accepted as
named per-file entries on the agents `-models` contract.
*Why:* agents still owns and performs the write (R10.1 holds); changing
`record_tool_call` to take a value object is an API change beyond a move.
*Cost if wrong:* the follow-up gives `record_tool_call` a DTO signature
(ADR-0027).

**R18.1** (Task 18) Accept the rewritten module path inside `BenchmarkError`'s
developer-facing message (and its test string).
*Why:* the same class as Ruling 7: module-path text must follow the move.
*Cost if wrong:* one string revert.

**R18.2** (Task 18) The eval-deadline constants (`EVAL_DEADLINE_SECONDS`,
`ABANDONED`, `UNFINISHED`) go to `llmops/domain/gate.py`; `eval_past_deadline`
and `LlmEvalRunRepository` go to `llmops/repository.py`.
*Why:* a repository nested under `services/` is non-standard; the R9.1
precedent.
*Cost if wrong:* trivial.

## Task 19 and later

**R19.1** (Task 19) Console scripts follow the spec: one thin root per command
in `fdi/cli/<cmd>.py`, delegating to the owning module's `modules/<m>/cli.py`
(retrieval's `main_retrieval` and `main_graph` share one module CLI).
`[project.scripts]` keeps `fdi.cli.<cmd>:main` and every command name. A
command that composes several modules (`fdi-agent`, `fdi-facts`, `fdi-mirror`)
stays whole in `fdi/cli/`.
*Why:* the spec is binding over the plan's brief; stable entry points.
*Cost if wrong:* re-point the scripts.

**R19.2** (Task 19) The Docker/boot smoke test must not touch the owner's running
stack: build images under a separate compose project, never `up` the api or
worker; boot uvicorn from the worktree against existing services.
*Why:* both clones share one compose project.
*Cost if wrong:* a weaker smoke test.

**R19.3** (Task 19) Accepted as built:
- (a) the lifespan is its own file (`fdi/lifespan.py`), and the one named rule-1
  edge from the API process to the worker is `fdi.lifespan -> fdi.workers.tasks`,
  guarded by `fdi-composition-root-workers`;
- (b) `fdi.infrastructure.db.models_registry` may import every module's
  `models` (importing them all is its job);
- (c) no `core/exceptions.py`: no app-owned base error existed to move;
- (d) `workers/tasks.py` keeps its composition glue beside the task shims (R15.2);
- (e) retrieval's CLI takes the stage-task loader injected by its root;
- (f) the old per-layer contracts were removed as covered by rules 1 and 3.
  This was wrong for `pipeline-no-asyncpg`, which nothing replaced; RF.1
  restored it as `asyncpg` in `fdi-domain-purity` plus
  `fdi-application-tier-no-asyncpg`;
- (g) the move tool's `check` left 19 intentional historical mentions.
*Why:* each follows the spec or an earlier ruling.
*Cost if wrong:* small moves.

**R20.1** (Task 20) Adopt the documentation minors in the same round
(guide step order, rule-2 notation, path prefixes, ADR follow-up wording).
*Why:* the R9.1 precedent; accuracy of the learning docs.
*Cost if wrong:* trivial.

**R21.1** (Task 21) llmops owns a `UsageLedger` Protocol port (the one write the
model test-call needs); usage's repository satisfies it, and the router gets it
through a FastAPI dependency provided by the composition root.
*Why:* `POST /models/{op}/test-call` is a model operation (it belongs in llmops),
but usage sits above llmops; a port keeps the order.
*Cost if wrong:* a small DI seam to remove.

**R23.1** (Task 23) Four cross-cutting fixes folded into Task 5: the correlation
id dependency moves to `fdi.observability.correlation`; the composition root
sets `app.state.spend_cap` and `app.state.model_probe` and each dependency reads
its own key; a static (mypy-checked) conformance assignment proves
`AzureOpenAIAgentClient` satisfies `ModelProbe`; the `uppercase` eval candidate
goes to evaluation.
*Why:* they shape the shared/infrastructure/observability layers, which Task 5
built; avoids hidden cross-module state.
*Cost if wrong:* small.

## After the final review

**RF.1** (final whole-branch review) One fix wave covering every
must-fix-before-merge and should-fix-now item: this register; the release
checklist's trigger paths and other stale docs; the import-linter gaps
(llmops `schemas` protected, an asyncpg guard, entrypoints removed from the
`-models` contracts); dropping the leading underscore from every name imported
from another file (agents' `_Args` → `Args`); moving the facts CLI's SQL into
repositories; the small template renames; pruning unused public exports; and
tidying stale prose and formatting.
*Why:* the owner's stated goal is a clean, standard codebase regardless of
rework; behaviour stays guarded by the freeze tests, a tool-schema diff and the
full integration suite.
*Cost if wrong:* a larger fix diff to review.
