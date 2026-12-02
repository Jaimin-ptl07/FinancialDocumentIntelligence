# Prompt and Model Registry (LLMOps Phase 2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the admin change any prompt's text, or the model a kind of call uses, without a code deploy. Each change goes through a gate: an eval showing no regression against live (where an eval exists), then the admin's approval. Approved changes are promoted from `local` to `prod`.

**Architecture:**
- **Registry.** Versioned prompt and model-config rows in Postgres. A per-process resolver caches the live set, with the in-code prompts as the outage fallback.
- **Pinning.** Every Agent run, LLM pipeline stage and extraction run pins its versions when it starts. Model choice enters every call at one point (`CallMeta.model`), and pricing follows the model config the call used.
- **Gate.** A new `llm_eval` job runs the covering eval with draft overrides beside live.
- **Screen.** An admin-only "Prompts & models" screen drives draft → eval → approve → roll back, and an export/import pair promotes approved versions to `prod`.

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy 2 async + Alembic (Postgres 18), Celery jobs and outbox, OpenTelemetry tracing (Phase 1), Next.js and React with vitest, the Monochrome Ledger CSS tokens.

**Spec:** `docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md`. Read it first. Section numbers below (§) refer to it.

## Global Constraints

- **Deploying changes nothing (§5.1).** At seeding, every in-code prompt becomes `live` with its **current version number and identical text**. That includes `v0` for `semantic_classify`, `fog_mapping`, `extract_field`, `extract_unit`, `ask` and `eval_judge`. Every `Operation` gets a v1 model config from `FDI_GPT_DEPLOYMENT` / `FDI_GPT_MODEL` / `FDI_LLM_*_COST_PER_MTOK_USD`, temperature 0.
- **One live and one draft per name.** At most one `live` and one `draft` per prompt name, and per operation's model config.
- **No path serves a draft** without an explicit eval override, and the override is accepted only from the `llm_eval` job (§2 anti-goals).
- **Runs pin their versions at start.** That covers Agent runs at claim (resumes included), and stage runs and extraction runs at start (§5.2).
- **Stage artifact keys for seeded versions are byte-identical to today's (§5.3).** Registry material enters `key_material` only once the pinned version differs from the seed.
- **The gate is strict no-drop (§10.1).** Per kind, no drop in `accuracy`, `citation_validity` or `completion_rate`. For `fog.mapping`, no ground-truth value that live matched may be missed. There is no tolerance and no override.
- **The LLM judge never gates.** It is optional and its scores are only shown. By default only deterministic scores are computed.
- **Review-only operations:** `semantic.classify`, `extract.field` (incl. `extract_unit`) and `eval.judge`.
- **Eval evidence goes stale (§5.4)** when live's prompt or model-config version for the operation changes, or the draft is edited.
- **Admin only.** Every registry route requires `app_user.is_admin`. Every draft, edit, eval, approval, discard, rollback, promotion and code-draft creation writes an Audit event via `record_audit`.
- **`FDI_ENV=prod` allows only rollback and import.** Creating or editing drafts and running evals return 409 there (§5.8).
- **Known model prices are pre-filled** from a table in code with an as-of date (§10.2).
- **Every new `FDI_` setting** goes into `docker/compose.yml` `x-backend-env` and `.env.example` (the `test_compose_env` parity test).
- **Test runs** use the shared venv with `PYTHONPATH=<worktree>/backend/src`. Never run `uv add` or `uv sync`; no new dependency is needed.
- **Gates per task:** `mypy --strict src`, `ruff check src tests`, `lint-imports` (run unredirected from `backend/`). `core` imports no OTel, Sentry, DB or HTTP.

## Review Focus

- **Approval racing a running eval.** If live moves while an eval is running, approval must refuse (stale evidence), even though the eval later reports "passed". → Task 4.3 test `test_approve_refuses_when_live_moved_during_eval`.
- **Registry unreadable at boot or mid-run.** Calls fall back to the in-code text and the settings model, never a draft, and they log both hashes. A run already pinned keeps its pin. → Task 2.1 test `test_resolver_falls_back_to_code_never_draft`.
- **A deleted or renamed Azure deployment in a live config.** Calls fail with the model-call policy's `bad_request` / `http_404` and a `failed` ledger row, exactly as today. The screen's "Test call" catches it before approval. → Task 5.2 test `test_test_call_reports_unreachable_deployment`.
- **Pricing for a model with unknown prices.** Approval of a model config with missing prices is refused, so the spend cap never prices a call at 0. → Task 3.1 test `test_model_config_without_prices_cannot_be_approved`.
- **A prompt text edited to empty or whitespace, or past a sane size (> 100,000 chars).** It is rejected at save with 422, never stored as a draft. → Task 5.1 test `test_draft_text_validation`.

---

## Slice R1 — Registry core (no behaviour change)

### Task 1.1: Core types and the known-price table

**Files:**
- Modify: `backend/src/fdi/core/llm_call.py`
- Create: `backend/src/fdi/core/model_prices.py`
- Test: `backend/tests/unit/test_llm_call.py`, `backend/tests/unit/test_model_prices.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class ModelChoice: version: int; deployment: str; model: str; temperature: float; input_usd_per_mtok: float; output_usd_per_mtok: float`
  - `CallMeta.model: ModelChoice | None = None`. None means the client's own settings, as today.
  - `Prompt.meta(..., model: ModelChoice | None = None)`.
  - `KNOWN_PRICES: Mapping[str, tuple[float, float]]`, `PRICES_AS_OF: str`, `known_prices(model: str) -> tuple[float, float] | None`. These live in `core/model_prices.py`. Lookup is case-insensitive and strips a `-YYYY-MM-DD` suffix.

- [ ] **Step 1:** Write tests.
  - `test_call_meta_carries_model_choice`: `Prompt("p", 1, "t").meta(Operation.PLAN, model=ModelChoice(2, "dep", "gpt-4.1", 0.0, 2.0, 8.0)).model.deployment == "dep"`.
  - `test_known_prices_strip_build_date`: `known_prices("gpt-4.1-2025-04-14") == known_prices("GPT-4.1")`, and `known_prices("unknown-model") is None`.
- [ ] **Step 2:** Run them. Expected: FAIL (ImportError).
- [ ] **Step 3:** Implement. Seed the table with `gpt-4.1`, `gpt-4.1-mini`, `gpt-4.1-nano`, `gpt-4o` and `gpt-4o-mini` at Azure's list USD per M tokens, and put the as-of date in `PRICES_AS_OF`. Check the current Azure prices when implementing; don't copy them from memory.
- [ ] **Step 4:** Run the tests. Expected: PASS. Run `lint-imports`: `core` stays pure.
- [ ] **Step 5:** Commit: `feat(registry): ModelChoice on CallMeta and known model prices`.

### Task 1.2: Tables, ORM and repository (migration 0034)

**Files:**
- Create: `backend/alembic/versions/0034_llm_registry.py` (down_revision `0033`)
- Modify: `backend/src/fdi/platform/db/models.py`
- Create: `backend/src/fdi/platform/db/llm_registry_repository.py`
- Test: `backend/tests/integration/test_llm_registry_repository.py`

**Interfaces:**
- Produces:
  - **Tables:**
    - `llm_prompt_version` (`id` uuid pk, `prompt_name` varchar(64), `version` int, `text` text, `hash` varchar(12), `status` varchar(12) in (`draft`, `live`, `retired`), `origin` varchar(12) in (`seed`, `screen`, `code`, `import`), `code_revision` varchar(40) null, `note` text null, `created_by`/`approved_by` fk app_user null, `created_at`, `approved_at`, `eval_run_id` uuid null).
    - `llm_model_config` (same lifecycle columns plus `operation` varchar(32), `deployment` varchar(64), `model` varchar(64), `temperature` float, `input_usd_per_mtok` / `output_usd_per_mtok` numeric(10,4) null).
    - Constraints: unique (`prompt_name`, `version`) and (`operation`, `version`). Partial unique indexes: one `live` and one `draft` per name / operation.
    - `llm_usage_event` gains `model_config_version` int null and `cost_usd` numeric(14,8) null.
  - **`LlmRegistryRepository(session)`:**
    - `live_prompts() -> dict[str, PromptVersionRow]`, `live_models() -> dict[str, ModelConfigRow]`.
    - `prompt_history(name) -> list[PromptVersionRow]`, `model_history(op) -> list[ModelConfigRow]`.
    - `draft_prompt(name) -> PromptVersionRow | None`, `draft_model(op) -> ModelConfigRow | None`.
    - `create_prompt_draft(name, text, *, origin, user_id, note, code_revision=None) -> PromptVersionRow` and `create_model_draft(op, *, deployment, model, temperature, prices, user_id, note) -> ModelConfigRow`. Each creates the next version number, or replaces an existing draft's content when the origin is the same.
    - `make_live(kind: Literal["prompt", "model"], row_id, *, user_id, eval_run_id) -> None`, which retires the previous live row.
    - `discard_draft(kind, row_id) -> None`.

- [ ] **Step 1:** Write `test_one_live_one_draft_per_name`: inserting a second `live` for the same name raises `IntegrityError`, while two retired rows are fine.
- [ ] **Step 2:** Write `test_make_live_retires_previous_and_records_approver`.
- [ ] **Step 3:** Run them. Expected: FAIL (no table).
- [ ] **Step 4:** Implement the migration, models and repository. In the migration, check that `upgrade` → `downgrade` → `upgrade` runs cleanly on an empty Postgres 18.
- [ ] **Step 5:** Run them. Expected: PASS. Commit: `feat(registry): versioned prompt and model-config tables (0034)`.

### Task 1.3: Seeding and code drafts

**Files:**
- Create: `backend/src/fdi/pipeline/llm_registry.py` (the registry's pipeline module, which later tasks extend)
- Modify: `backend/src/fdi/pipeline/agent_prompts.py` (export `ALL_PROMPTS`: every `Prompt` in the codebase, the 9 agent prompts plus the 6 core ones)
- Modify: `backend/src/fdi/workers/agent_cli.py` (`fdi-agent seed-registry`, which runs in the compose `migrate` service after alembic)
- Test: `backend/tests/integration/test_llm_registry_seed.py`

**Interfaces:**
- Consumes: Task 1.2 repository, Task 1.1 `known_prices`.
- Produces:
  - `async def seed_registry(session, settings, *, code_revision: str | None) -> SeedReport`.
  - `SeedReport(seeded_prompts: list[str], seeded_models: list[str], code_drafts: list[str])`.
  - `ALL_PROMPTS: tuple[Prompt, ...]`.

- [ ] **Step 1:** Tests.
  - `test_seed_is_identity`: after seeding, every `Prompt` in `ALL_PROMPTS` has a `live` row with the same `version`, `text` and `hash`, including `semantic_classify` at **0**. Every `Operation` has a v1 model config from settings.
  - `test_seed_is_idempotent`: running it twice gives the same rows.
  - `test_changed_code_prompt_becomes_code_draft`: seed, then monkeypatch one prompt's text and seed again. The result is a `draft` with `origin="code"` and live unchanged. A third seed with the same text creates nothing new.
  - `test_code_text_matching_a_retired_version_creates_no_draft`.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement `seed_registry` (§5.1, §5.9). Model-config prices come from settings. Record an Audit event `llm_registry.code_draft` for each code draft, with `actor_kind=system`.
- [ ] **Step 4:** Run them. Expected: PASS.
- [ ] **Step 5:** Wire `seed-registry` into the `migrate` service command in `docker/compose.yml`, after `fdi-agent setup-checkpoints`.
- [ ] **Step 6:** Commit: `feat(registry): seed live versions from code; changed code prompts become drafts`.

## Slice R2 — Calls use the registry (pinning)

### Task 2.1: Resolver with cache, NOTIFY and fallback

**Files:**
- Modify: `backend/src/fdi/pipeline/llm_registry.py`
- Test: `backend/tests/unit/test_llm_resolver.py`, `backend/tests/integration/test_llm_resolver_notify.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class PinnedVersions: prompts: Mapping[str, Prompt]; models: Mapping[str, ModelChoice]`, with methods `prompt(name: str) -> Prompt`, `model(op: Operation) -> ModelChoice | None` and `as_record() -> dict[str, object]` (`{"prompts": {name: version}, "models": {op: version}, "hashes": {name: hash}}`).
  - `class LlmRegistry` with:
    - `async pin(self) -> PinnedVersions`, which returns live, served from cache within `refresh_seconds`;
    - `async pin_with_overrides(self, overrides: Overrides) -> PinnedVersions`, for the eval job only;
    - `on_notify(self) -> None`, which invalidates the cache.

    Its constructor is `LlmRegistry(session_factory, *, refresh_seconds: float = 30.0, fallback: PinnedVersions)`.
  - `fallback_versions(settings) -> PinnedVersions`, built from `ALL_PROMPTS` plus a `ModelChoice` from settings.
  - `NOTIFY_CHANNEL = "fdi_llm_registry"`, and `async notify(session) -> None`, which issues `NOTIFY` in the caller's transaction.
  - `Overrides(prompt_ids: Mapping[str, str], model_ids: Mapping[str, str])`, keyed by name or operation and holding draft row ids.

- [ ] **Step 1:** Unit tests with a fake repository source.
  - `test_resolver_caches_until_refresh`.
  - `test_resolver_falls_back_to_code_never_draft`: the source raises. `pin()` returns the fallback, a warning is logged with both hashes, and a draft present in the fake source is never returned.
  - `test_overrides_only_via_pin_with_overrides`.
- [ ] **Step 2:** Integration test `test_notify_invalidates_cache`: two `LlmRegistry` instances; approving a version in one session plus `notify` makes the other's next `pin()` see it within 1 s.
- [ ] **Step 3:** Run. Expected: FAIL. Implement. LISTEN runs on a dedicated asyncpg connection per process, started lazily; if it drops, the polling interval still bounds staleness. Run. Expected: PASS.
- [ ] **Step 4:** Commit: `feat(registry): cached resolver with LISTEN/NOTIFY and code fallback`.

### Task 2.2: Clients honour `CallMeta.model`

**Files:**
- Modify: `backend/src/fdi/platform/agent.py`, `platform/extractor.py`, `platform/semantic.py`
- Test: `backend/tests/unit/test_model_policy.py` (the clients' fake-SDK tests)

**Interfaces:**
- Consumes: `CallMeta.model` (Task 1.1).
- Produces: each client calls `create(model=meta.model.deployment if meta.model else self._deployment, temperature=meta.model.temperature if meta.model else 0)`. `call_usage(...)` gains `model_config_version` and `cost_usd`. Cost is computed from `meta.model` prices when present, else None.

- [ ] **Step 1:** Test `test_client_uses_the_pinned_deployment_and_temperature`. The fake SDK records its kwargs: `model == "mini"` and `temperature == 0.2` when `meta.model` says so; the old defaults apply without it.
- [ ] **Step 2:** Test `test_usage_carries_cost_from_model_choice`: 1,000,000 input tokens at $2.0 plus 100,000 output at $8.0 gives `cost_usd == 2.8`.
- [ ] **Step 3:** Implement. Add the `fdi.model_config.version` span attribute to `tracing.SPAN_KEYS` and set it in `_request_attributes`.
- [ ] **Step 4:** Run the unit suite for the three clients. Expected: PASS. Commit: `feat(registry): clients call the pinned deployment and price the call`.

### Task 2.3: Agent runs pin at claim

**Files:**
- Modify: `backend/src/fdi/pipeline/agent_runs.py` (`RuntimeDeps.registry: LlmRegistry | None`; `RunContext.pinned`; `RunContext.prompt(name)`; `RunContext.complete` sets `meta = replace(meta, model=self.pinned.model(meta.operation))`)
- Modify: `backend/src/fdi/pipeline/supervisor.py`, `research_reports.py`, `agent_graphs.py`, `ask.py`. Replace every module-constant prompt use with `ctx.prompt("<name>")`; `AGENT_PROMPTS` becomes a name map. The outcome's `versions` becomes `ctx.pinned.as_record() | {"graph": ...}`.
- Modify: `backend/src/fdi/workers/tasks.py` (build `LlmRegistry` once per worker process)
- Test: `backend/tests/integration/agent_runtime/test_registry_pinning.py`

**Interfaces:**
- Consumes: Task 2.1 `PinnedVersions` and `LlmRegistry.pin`; Task 2.2.
- Produces:
  - `agent_run.versions` holds `PinnedVersions.as_record()` as soon as the run is claimed, so a resume re-pins from it.
  - `RunContext.prompt(name: str) -> Prompt`.
  - Agent-run params may carry `llm_overrides` (an `Overrides` dict). This is honoured **only** when the run's `api_job` kind is `llm_eval`, and ignored with a warning otherwise.

- [ ] **Step 1:** Test `test_run_keeps_its_versions_across_a_mid_run_approval`. A scripted supervisor run (RoleAgent) pauses on an Approval, a new `research` version is made live, and the run resumes. Every `research.turn` call's `fdi.prompt.version` is still the old version, and `agent_run.versions["prompts"]["research"]` is the old version.
- [ ] **Step 2:** Test `test_new_run_uses_new_live_version_and_model`. After approval, a new run's `model.call` spans carry the new prompt version and `gen_ai.request.model`, the new deployment.
- [ ] **Step 3:** Test `test_overrides_ignored_outside_eval_jobs`.
- [ ] **Step 4:** Run. Expected: FAIL. Implement. Run the whole `tests/integration/agent_runtime`. Expected: PASS. Existing assertions on `versions` shape may need updating; keep `graph`.
- [ ] **Step 5:** Commit: `feat(registry): agent runs pin prompt and model versions at claim`.

### Task 2.4: LLM stages and extraction runs pin; cache keys

**Files:**
- Modify: `backend/src/fdi/pipeline/run.py`. For `LLM_STAGES`, pin once before the stage body and pass it via `services["llm_pinned"]`.
- Modify: `backend/src/fdi/pipeline/stages/semantic.py`, `stages/fog_mapping.py`. They use `pinned.prompt(...)` and `pinned.model(...)`. `key_material` adds `f"{prompt.hash}:{model.version}"` **only when** it differs from the seed (`origin == "seed"`, version 1 config).
- Modify: `backend/src/fdi/platform/semantic.py` (take the system prompt text as an argument instead of importing `CLASSIFY_PROMPT`)
- Modify: `backend/src/fdi/pipeline/extraction_runs.py`, `pipeline/extractor.py`. They pin in `execute_run` and use the pinned `extract_field` / `extract_unit` prompts and model. The read-cache key keeps using prompt hash and deployment.
- Test: `backend/tests/integration/test_semantic_stage.py`, `test_extractions_api.py`, `backend/tests/unit/test_stage_core_digest.py`

**Interfaces:**
- Consumes: Task 2.1 and Task 2.2.
- Produces: `LlmRegistry` is available in stage `services` and in `EngineDeps.registry`.

- [ ] **Step 1:** Test `test_seeded_semantic_key_is_unchanged`. With seeded v0 the semantic artifact key equals the key computed without the registry; the `key_material` string is unchanged.
- [ ] **Step 2:** Test `test_new_semantic_version_misses_the_cache`. After a new live `semantic_classify` version, the same Report's semantic run computes a new key and calls the model again.
- [ ] **Step 3:** Test `test_extraction_uses_pinned_extract_model`. An extraction run after an `extract.field` model change calls the new deployment and does not reuse reads made with the old one.
- [ ] **Step 4:** Implement. Re-record `test_stage_core_digest` entries per that test's rule (body unchanged).
- [ ] **Step 5:** Run the semantic, FOG and extraction integration files. Expected: PASS. Commit: `feat(registry): LLM stages and extraction runs pin versions; keys change only off-seed`.

## Slice R3 — Pricing per model config

### Task 3.1: Cost on the ledger and one pricing expression

**Files:**
- Modify: `backend/src/fdi/platform/db/repository.py` (`record_llm_call` writes `cost_usd` and `model_config_version` from `usage`)
- Modify: `backend/src/fdi/pipeline/spend.py`
  - Add `def cost_usd_expr(e: type[LlmUsageEvent], prices: SpendCap) -> ColumnElement[float]`, which returns `coalesce(e.cost_usd, (e.input_tokens*in + e.output_tokens*out)/1e6)`.
  - `SpendCap.tokens_for` uses the dearest price among live model configs: add the `dearest_usd_per_mtok: float | None` field, filled by the caller from `live_models()`.
- Modify every reader to use the expression: `pipeline/agent_ops.py:spend_report`, `api/routes.py` usage endpoints (lines ~681, 740, 1435–1501), `api/v1/agent_runs.py:185`, `workers/agent_cli.py:costs`.
- Modify: `fdi-agent setup-langfuse` upserts one Langfuse model per distinct live `model`, with that config's prices.
- Test: `backend/tests/integration/test_usage_repository.py`, `backend/tests/integration/agent_runtime/test_spend_cap.py`, `backend/tests/unit/test_llm_registry_rules.py`

**Interfaces:**
- Consumes: Task 2.2 `cost_usd` on `LlmCallUsage`.
- Produces: `cost_usd_expr`, and `validate_model_config(row) -> list[str]` in `pipeline/llm_registry.py`, which returns problems. Missing prices count as a problem.

- [ ] **Step 1:** Test `test_spend_mixes_priced_and_legacy_rows`. One row has `cost_usd=0.5`. One legacy row has null cost and 1M input tokens at the settings price of $2.5. The total is 3.0 USD, times the INR rate.
- [ ] **Step 2:** Test `test_spend_cap_counts_a_cheap_model_cheaply`. A run on a config priced at 1/10 spends 1/10 of the cap.
- [ ] **Step 3:** Test `test_model_config_without_prices_cannot_be_approved` (unit: `validate_model_config` returns `["prices are required"]`).
- [ ] **Step 4:** Implement. Run the touched integration files. Expected: PASS. Commit: `feat(registry): price every call at its model config; one cost expression`.

## Slice R4 — The eval gate

### Task 4.1: Operation → eval map and the regression rule (pure)

**Files:**
- Create: `backend/src/fdi/core/llm_gate.py`
- Test: `backend/tests/unit/test_llm_gate.py`

**Interfaces:**
- Produces:
  - `EVAL_FOR: Mapping[Operation, EvalPlan | None]`. `EvalPlan(kind: Literal["s1", "fog"], subset: tuple[str, ...])`, where the subset holds S1 benchmark kinds or ground-truth issuers.
    - The S1 operations map as in §5.4 (`understand`, `research.turn`, `synthesize` → all kinds). The rest get their matching kinds; the builder settles these with the owner at the Task 4.1 review.
    - `fog.mapping` → `("TCS", "RIL", "REMC")`.
    - The review-only operations map to None.
  - `def regression(live: EvalSide, draft: EvalSide) -> Verdict`. `EvalSide(per_kind: Mapping[str, KindScores], items: Mapping[str, bool])`. `Verdict(passed: bool, drops: list[str], regressed_items: list[str])`. Strict: any drop in `accuracy`, `citation_validity` or `completion_rate` for any kind, or any item True→False, fails.
  - `def is_stale(eval_versions: Mapping[str, int], live_now: Mapping[str, int], draft_hash_then: str, draft_hash_now: str) -> bool`.

- [ ] **Step 1:** Tests.
  - `test_equal_scores_pass`.
  - `test_any_metric_drop_fails`: accuracy 0.90 → 0.89 gives `drops == ["fact_lookup.accuracy 0.90→0.89"]`.
  - `test_item_regression_fails_even_with_equal_totals`: one item flips each way, so the totals are equal but the verdict fails and lists the item.
  - `test_review_only_operations_have_no_eval`.
  - `test_stale_when_live_moved_or_draft_edited`.
- [ ] **Step 2:** Run. Expected: FAIL. Implement. Run. Expected: PASS. Commit: `feat(registry): eval map, strict regression rule, staleness`.

### Task 4.2: The `llm_eval` job

**Files:**
- Modify: `backend/src/fdi/pipeline/jobs.py` (`JobKind` gains `"llm_eval"`)
- Create: `backend/src/fdi/pipeline/llm_eval.py`
- Create: migration `0035_llm_eval_run.py`, adding the `llm_eval_run` table:
  - `id`, `kind` (`prompt` / `model`), `draft_row_id`;
  - `versions` jsonb: both sides' prompt and model versions for the operation, plus `code_revision`;
  - `plan` jsonb, `status`, `verdict` jsonb, `scores` jsonb, `include_judge` bool;
  - `estimate_inr`, `cost_inr`, `report_key`, `created_by`, `created_at`, `finished_at`.
- Test: `backend/tests/integration/test_llm_eval_job.py`

**Interfaces:**
- Consumes: Task 4.1, Task 2.3 overrides, `fdi.core.answer_scoring.score_run(benchmark, answers) -> EvalReport`, `fdi.core.benchmark.parse_benchmark`, `fdi.core.scoring.score_document`, and the benchmark files under `docs/groundtruth/benchmark/v0` (copied into the image, or read from `FDI_BENCHMARK_DIR`, a new optional setting with a compose and `.env.example` entry).
- Produces:
  - `async def start_eval(session, *, draft_row_id, kind, include_judge, user_id) -> LlmEvalRun`, which enqueues the job.
  - `async def run_eval(eval_id, services) -> None`, the job body:
    - **S1:** for each subset item, submit **two** supervisor runs, one with no overrides (live) and one with `llm_overrides` (draft), owned by the admin who started the eval, so the eval's spend counts against their daily cap and shows in `costs`. Wait for both, build `EndpointAnswer`s, then `score_run` each side and compute the `regression` verdict. The judge runs only when `include_judge`.
    - **FOG:** run `fog_mapping` for each ground-truth Report under **eval-only artifact keys** (prefix `eval/`). Score both sides' artifacts with `score_document`. Never run `fog_reason` or the stages after it.
    - Write `verdict`, `scores` and the Markdown report to MinIO, plus Langfuse trace ids per item.
  - `estimate_eval_inr(plan, recent_costs) -> float`.

- [ ] **Step 1:** Test `test_s1_eval_compares_live_and_draft_on_same_items`. Use RoleAgent scripts where the draft answers one item wrong. Verdict: failed, `regressed_items == [that item]`, and both sides ran the same item ids.
- [ ] **Step 2:** Test `test_eval_writes_nothing_live`. After a FOG eval, no `stage_run` row for `fog_mapping` was added under a live key, the live artifact keys are unchanged, and no `financial_fact` rows changed. After an S1 eval, the eval runs' ledger rows have `source` prefixed `eval_`, and the runs are owned by the admin who started the eval.
- [ ] **Step 3:** Test `test_eval_records_versions_on_both_sides`.
- [ ] **Step 4:** Implement. Run. Expected: PASS. Commit: `feat(registry): llm_eval job runs the covering eval beside live`.

### Task 4.3: Approve, discard, roll back

**Files:**
- Modify: `backend/src/fdi/pipeline/llm_registry.py`
- Test: `backend/tests/integration/test_llm_registry_lifecycle.py`

**Interfaces:**
- Consumes: Tasks 1.2, 3.1, 4.1, 4.2.
- Produces:
  - `async def approve(session, *, kind, row_id, user_id, note) -> None`. It raises `GateRefused(reason)` when an eval exists and its latest run did not pass, when the evidence is stale, or when `validate_model_config` has problems. Otherwise it makes the row live, writes an Audit event (`llm_registry.approved`, with versions and `eval_run_id`), and calls `notify`.
  - `async def rollback(session, *, kind, name_or_op, version, user_id) -> None`, which needs no eval and writes `llm_registry.rolled_back`.
  - `async def discard(...)`, which writes `llm_registry.discarded`.
  - Review-only operations approve with no eval.

- [ ] **Step 1:** Test `test_approve_requires_passed_fresh_eval` (no eval → refused; failed eval → refused; passed → live).
- [ ] **Step 2:** Test `test_approve_refuses_when_live_moved_during_eval`.
- [ ] **Step 3:** Test `test_review_only_approves_without_eval`.
- [ ] **Step 4:** Test `test_rollback_restores_and_audits`.
- [ ] **Step 5:** Implement. Run. Expected: PASS. Commit: `feat(registry): approve, discard and roll back through the gate`.

## Slice R5 — Admin API, environments and promotion

### Task 5.1: Admin API

**Files:**
- Create: `backend/src/fdi/api/v1/llm_registry.py` (router `/admin/llm-registry`)
- Modify: `backend/src/fdi/api/deps.py` (`AdminUserDep` returns 403 unless `is_admin`)
- Modify: the OpenAPI snapshot `frontend/lib/api/v1-openapi.json` and `v1.d.ts` (regenerate)
- Test: `backend/tests/integration/test_llm_registry_api.py`

**Interfaces:**
- Produces, under `/api/v1/admin/llm-registry`:
  - `GET /operations`: per operation, its live prompt (name, version, hash), live model (deployment, model, version), draft summary, eval status and whether it is review-only.
  - `GET /prompts/{name}`: history plus draft text plus a diff against live (unified, server-side).
  - `PUT /prompts/{name}/draft {text, note}`.
  - `GET /models/{op}`.
  - `PUT /models/{op}/draft {deployment, model, temperature, input_usd_per_mtok?, output_usd_per_mtok?, note}`. When prices are omitted they are pre-filled from `known_prices`, and the response carries `prices_as_of`.
  - `POST /{kind}/{name}/draft/eval {include_judge}` → 202 with `eval_id` and `estimate_inr`.
  - `GET /evals/{id}`.
  - `POST /{kind}/{name}/draft/approve {note}`, which returns 409 with the reason on `GateRefused`.
  - `DELETE /{kind}/{name}/draft`.
  - `POST /{kind}/{name}/rollback {version}`.

- [ ] **Step 1:** Test `test_non_admin_gets_403_everywhere` (parametrised over every route).
- [ ] **Step 2:** Test `test_draft_text_validation`: empty or whitespace text, or over 100,000 characters, returns 422.
- [ ] **Step 3:** Test `test_model_draft_prefills_known_prices`.
- [ ] **Step 4:** Test `test_full_flow_review_only_operation` (draft → approve → `operations` shows the new live).
- [ ] **Step 5:** Implement. Regenerate the OpenAPI snapshot; the frontend drift test must pass. Commit: `feat(registry): admin API`.

### Task 5.2: Test call

**Files:** `backend/src/fdi/api/v1/llm_registry.py` (`POST /models/{op}/test-call {deployment}`), `backend/tests/integration/test_llm_registry_api.py`

**Interfaces:** It sends one tiny chat completion through `AzureOpenAIAgentClient` with a `ModelChoice` for that deployment. It returns `{ok, model_build, error_kind}` and records a ledger row with `source="registry_test"`.

- [ ] **Step 1:** Test `test_test_call_reports_unreachable_deployment`: the fake SDK raises 404, so the result is `ok=false, error_kind="http_404"`.
- [ ] **Step 2:** Test `test_test_call_returns_served_build`.
- [ ] **Step 3:** Implement. Run. Commit: `feat(registry): test call for a model draft`.

### Task 5.3: `prod` mode and promotion

**Files:**
- Modify: `backend/src/fdi/pipeline/llm_registry.py` (`export_approved(session, since: datetime | None) -> dict`; `import_approved(session, bundle, *, user_id) -> ImportReport`)
- Modify: `backend/src/fdi/workers/agent_cli.py` (`fdi-agent registry-export --out FILE [--since]`, `fdi-agent registry-import FILE`)
- Modify: `backend/src/fdi/api/v1/llm_registry.py` (in `FDI_ENV=prod` the draft and eval routes return 409 `"drafting is done on local; promote with registry-export/import"`; rollback stays)
- Test: `backend/tests/integration/test_llm_registry_promotion.py`

**Interfaces:**
- Produces a bundle in JSON: `{"exported_at", "source_env", "versions": [{kind, name_or_op, version, text|config, hash, approved_by_email, approved_at, note, eval: {verdict, scores, versions} | null}]}`.
- Import makes each version live in order, with `origin="import"`, writes `llm_registry.promoted` Audit events with the evidence, and notifies. It is idempotent: a version already present with the same hash is skipped. The same name and version with a different hash is refused.

- [ ] **Step 1:** Test `test_export_import_round_trip_keeps_name_version_hash`.
- [ ] **Step 2:** Test `test_import_refuses_conflicting_hash`.
- [ ] **Step 3:** Test `test_prod_refuses_drafting_and_evals_but_allows_rollback`.
- [ ] **Step 4:** Implement. Run. Commit: `feat(registry): promote approved versions from local to prod`.

### Task 5.4: Health check lists unapproved code drafts

**Files:** `backend/src/fdi/pipeline/agent_ops.py`, `backend/tests/integration/agent_runtime/test_agent_ops.py`

- [ ] **Step 1:** Test `test_health_lists_code_drafts`: a code draft makes `check_alerts` return `llm_registry_code_drafts: research (from code abc1234)`.
- [ ] **Step 2:** Implement. Run. Commit: `feat(registry): health lists prompts changed in code awaiting approval`.

## Slice R6 — The "Prompts & models" screen

### Task 6.1: Section, list and admin gating

**Files:**
- Create: `frontend/app/prompts/page.tsx`, `frontend/components/prompts/OperationList.tsx` (+ `.test.tsx`)
- Modify: the navigation shell (the existing section nav component) to show "Prompts & models" only when the session user is an admin
- Modify: `frontend/lib/api/` client hooks (typed from the snapshot)

**Interfaces:** It consumes `GET /operations`. It mirrors `components/schemas/SchemaList.tsx` patterns and the Monochrome Ledger tokens. `--tether` is reserved for provenance and is not used here.

- [ ] **Step 1:** vitest `OperationList renders live prompt, model and draft state per operation`, and `hides the section for non-admins`.
- [ ] **Step 2:** Implement. Run `pnpm test` and `pnpm typecheck`. Commit: `feat(frontend): Prompts & models list (admin only)`.

### Task 6.2: Prompt draft editor and diff

**Files:** `frontend/components/prompts/PromptDraft.tsx` (+ test)

- [ ] **Step 1:** Tests.
  - `edits a draft and saves with a note`.
  - `shows a line diff against live`.
  - `shows the 'from code' badge with the revision`.
  - `blocks saving empty text`.
- [ ] **Step 2:** Implement (the diff comes from the API). Commit.

### Task 6.3: Model draft panel

**Files:** `frontend/components/prompts/ModelDraft.tsx` (+ test)

- [ ] **Step 1:** Tests.
  - `pre-fills known prices and shows the as-of date`.
  - `requires prices for an unknown model`.
  - `test call shows the served build or the error`.
  - `warns that an extract.field model change re-reads every Field`.
- [ ] **Step 2:** Implement. Commit.

### Task 6.4: Eval panel, approval, history and rollback

**Files:** `frontend/components/prompts/EvalPanel.tsx`, `HistoryPanel.tsx` (+ tests)

- [ ] **Step 1:** Tests.
  - `shows estimate, the optional judge checkbox and progress`.
  - `lists regressed items with Langfuse links`.
  - `Approve is disabled unless the latest eval passed and is fresh` (enabled for review-only operations, with the label "Review only").
  - `rollback asks for confirmation and shows the new live`.
  - `in prod the draft and eval controls are hidden`.
- [ ] **Step 2:** Implement. Run the frontend suite and the OpenAPI drift check. Commit: `feat(frontend): eval, approval, history and rollback`.

## Slice R7 — Docs and the release check

### Task 7.1: ADR, operations doc and CONTEXT

**Files:**
- Create: `docs/adr/0025-prompts-and-models-are-versioned-in-fdi-gated-by-eval-and-admin.md`
- Modify: `docs/operations/llm-observability.md` (a "Changing prompts and models" section: the flow, promotion commands, rollback)
- Modify: `CONTEXT.md` (terms: Prompt version, Model config, Draft, Live, Eval gate, Promotion)

- [ ] **Step 1:** Write the docs. Commit: `docs: ADR-0025 and the registry runbook`.

### Task 7.2: Release check (manual, live)

- [ ] **Step 1:** On `local`:
  1. Draft a one-word change to `synthesize`.
  2. Run its eval (S1 subset).
  3. Approve.
  4. Ask one Research question, and confirm the trace shows the new `prompt.version` and the ledger row its `cost_usd`.
  5. Roll back.
- [ ] **Step 2:** Export and import into a second database standing in for `prod`. Confirm that the version, hash and Audit events match there.
- [ ] **Step 3:** Record the results in the epic issue.

---

## Delivery

Each slice is one PR against `main`, in order R1 → R7. A slice is merged before the next starts, because later slices consume earlier interfaces. Create one GitHub issue per slice under a new epic "LLMOps Phase 2: prompt and model registry", as Phase 1 did.
