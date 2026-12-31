# Reliable Report Processing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every Report either finishes processing or says why it did not, without paying twice, and an admin can run a Batch under a spending limit.

**Architecture:** Each step of a Report becomes a leased `stage_run` row that belongs to a `processing_run`. The queued row is the durable request: a dispatcher publishes its id to RabbitMQ, a worker claims it, and finishing it queues the next steps in the same transaction. The existing relay (ADR-0010) dispatches, sweeps lost work and repairs. Paid answers and OCR operations are saved as they happen.

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy 2 async, Alembic, Celery 5.6.3 (prefork), RabbitMQ 4.3.2, Postgres 18, MinIO, Milvus, Next.js 16, React 19, TanStack Query, Playwright. New library: `pypdf`.

**Spec:** `docs/superpowers/specs/2026-12-31-reliable-report-processing-design.md`

## Global Constraints

- No paid Azure calls in any test, harness run or measurement. A live check of one Report needs the user's separate approval.
- Extend `documents`, `jobs`, `usage`, `companies`, `facts` and the relay. No new module. `lint-imports` must pass (run it unredirected from `backend/`; redirecting stdout makes it exit 1 falsely).
- State lives in Postgres. RabbitMQ carries only step ids; Redis holds nothing that matters.
- Old Reports are never reprocessed by a migration, the repair check or a new step version.
- `lease_seconds` 120, heartbeat every quarter, no new paid call after two thirds without renewal.
- Attempts: `rate_limited` 5, `unavailable` 5, `worker_lost` 3, `timed_out` 2, `resource` 3, `missing_input` 1 rebuild, `refused` 1, `uncertain_charge` 1 repeat per Report, `code_error` 2. Backoff 30 s, 2 min, 8 min, 15 min with jitter.
- Breaker: opens after 3 failures in a row or an Azure wait over 60 s; 30 s cooldown doubling to 10 min; a step stops after 24 hours of outage.
- Time limits: `ocr` 30 min, `semantic` 4 h, others 1 h. Resend an unclaimed message after 5 min. Repair check every 5 min.
- Every number above is a `Settings` field with that default.
- `SplitLanes`, breakers and the repair check each have an on/off setting and stay only if measured to help.
- Migrations are additive, numbered from `0041` in task order. If `main` has moved, renumber and regenerate snapshots. Text columns that hold model or Report text are `sa.JSON`/`sa.Text`, never `JSONB` (JSONB rejects `\u0000`).
- Terms from `CONTEXT.md`: Report, Processing run, Batch, Finished with gaps, Invitee, Awaiting confirmation.
- User-facing text never contains raw exception text; admins see it in a separate field.
- `mypy --strict src`, `ruff check .`, `alembic check` drift test, unit and integration suites pass at every commit. At most 2 integration shards at once.
- When a route changes, from `backend/`: `python -m fdi.api.openapi > ../frontend/lib/api/v1-openapi.json`, then `corepack pnpm run gen:api` in `frontend/`, and refresh `tests/unit/architecture/snapshots/openapi_full.json` as `test_behaviour_freeze.py` describes.
- Commit, push and PR only as the user authorises. The commit step of every task is: `git add` the files listed in that task, then `git commit` with the message given.

## Review Focus

1. A Report is deleted while one of its steps is waiting on Azure: the step ends quietly and leaves nothing behind (Task 12).
2. The same person presses Retry twice, or two people press it together: one Processing run (Task 13).
3. A Report processed before E2 is corrected to another Company: its facts move without any paid step (Task 6).
4. A PDF that is encrypted or whose pages cannot be counted is added to a Batch: it is costed at 500 pages, not refused or treated as free (Task 17).
5. The clock of a worker differs from the database: leases, waits and time limits use database time only (Task 4).

## File Structure

Paths under `backend/src/fdi/` unless noted.

| File | Responsibility |
|---|---|
| `modules/documents/models.py` | `ProcessingRun`, extended `StageRun`, `ServiceHealth`, `PaidAnswer`, `OcrOperation`, `ProcessingBatch` |
| `modules/documents/repositories/steps.py` | Claim, renew, finish, fail, queue and find steps; open and close Processing runs |
| `modules/documents/repositories/health.py`, `paid.py`, `batches.py`, `status.py` | One table group each |
| `modules/documents/pipeline/planning.py` | Pure: which steps are ready, what a run covers |
| `modules/documents/pipeline/failures.py` | Pure: failure kinds, classification, retry rules, messages |
| `modules/documents/pipeline/step.py` | `run_step`: execute one claimed step |
| `modules/documents/services/processing.py` | Request, settle, retry and close Processing runs |
| `modules/documents/services/dispatching.py` | Publish due steps within limits; sweep; repair |
| `modules/documents/services/paid_calls.py`, `ocr_operations.py` | Never pay twice |
| `modules/documents/services/status.py`, `batches.py` | What people see; Batches |
| `modules/jobs/leases.py` | adds `LeaseThread` |
| `modules/jobs/idempotency.py` | `Idempotency-Key` |
| `modules/companies/stages/company_link.py`, `modules/facts/stages/facts.py` | The two new steps |
| `shared/llm/paid.py` | `PaidCaller` protocol and `DirectCalls` |
| `backend/tests/harness/processing/` | Fake Azure, worker containers, scenarios |
| `frontend/lib/processing.ts`, `frontend/components/processing/`, `frontend/app/processing/` | Status, Retry, admin screens |

---

## Stage 1: Failure suite and baseline

### Task 1: Fake Azure and a real worker cluster

**Files:**
- Create: `backend/tests/harness/processing/{__init__,fake_azure,worker_app,cluster}.py`
- Create: `backend/tests/integration/documents/test_processing_cluster.py`
- Create: `backend/tests/harness/processing/report.pdf` (a 6-page made-up annual report, generated once by a script kept beside it)

**Interfaces:**
- Produces:
  - `FakeAzure`: async context manager, `url: str`, `ocr_submits: int`, `ocr_collects: int`, `chat_calls: list[str]` (request hashes), `vectors: dict[str, dict]`, `script(service: Literal["ocr","chat","vectors"], *replies: Reply)`, `delay(service, seconds)`.
  - `Reply(status: int = 200, retry_after: str | None = None, drop: Literal["before","after"] | None = None)`; `drop="after"` does the work, counts it, then closes the connection.
  - `Cluster`: async context manager started with `workers: int = 1`, `apis: int = 1`, `relays: int = 1`, `env: dict[str, str] = {}`; methods `upload(pdf: bytes, *, year: str) -> str`, `kill(role: str, index: int = 0)`, `start(role: str)`, `stop_service(name)`, `start_service(name)`, `purge_queue()`, `steps(doc_id) -> list[dict]`, `until(predicate, timeout_s: float) -> float`.

- [ ] **Step 1: Write the failing test**

```python
@pytest.mark.harness
async def test_a_report_is_processed_by_real_workers(scenario) -> None:
    scenario.row("P0", fault="none", expected="every step done", epic="E2")
    async with FakeAzure() as azure, Cluster(azure) as c:
        doc = await c.upload(REPORT_PDF, year="FY2024-25")
        await c.until(lambda s: s.latest(doc, "index") == "done"
                      and s.latest(doc, "fog_reason") == "done", timeout_s=90)
        assert azure.ocr_submits == 1
        assert len(azure.chat_calls) == len(set(azure.chat_calls)) > 0
```

- [ ] **Step 2: Run it.** `uv run --directory backend pytest tests/integration/documents/test_processing_cluster.py -v`. Expected: FAIL, import error.
- [ ] **Step 3: Implement `FakeAzure`** as an HTTP server serving the paths the real SDKs call: `POST …/documentModels/{model}:analyze` (202 with `Operation-Location`), the matching result GET, `POST /openai/deployments/{name}/chat/completions` (a valid section label, or a valid empty mapping object, chosen by the prompt), and `/vectors` for upsert, delete and count.
- [ ] **Step 4: Implement `worker_app.py`**: imports `fdi.workers.app:app`, then replaces `BgeEmbeddingClient.from_settings` with a hash-based 384-value embedder and `MilvusVectorStore.from_settings` with a client of `/vectors`. No other product code is replaced, so the baseline measures the real pipeline.
- [ ] **Step 5: Implement `Cluster`** on testcontainers. Workers, API and relay run in containers of the image built from `backend/Dockerfile`, with `src` and `tests` mounted read-only, because prefork and hard time limits do not exist on Windows. All containers share one Docker network. `kill` uses SIGKILL. Default `env` sets `FDI_AGENT_LEASE_SECONDS=10`.
- [ ] **Step 6: Run it again.** Expected: PASS in under 2 minutes after the image exists.
- [ ] **Step 7: Commit** `test(processing): run the pipeline on real workers with a fake Azure`

### Task 2: Failure scenarios and the recorded baseline

**Files:**
- Create: `backend/tests/integration/documents/test_processing_failures.py`
- Modify: `scripts/failure_matrix.py`, `backend/tests/harness/plugin.py`
- Create: `docs/operations/failure-matrix/<date>-e2-baseline.{json,md}`

**Interfaces:**
- Consumes: `FakeAzure`, `Cluster`, `scenario`.
- Produces: `Scenario.measure(**values: float)` stored under `measures`; `failure_matrix.py run --epic E2 [--baseline X]`; the shared check `assert_clean(cluster, azure, doc_id)`.

- [ ] **Step 1: Write unit tests for the report**: `render()` given two reports shows completion rate, worst recovery, `reports_per_minute`, `p95_report_seconds` and `repeated_paid_calls`, before and after; `--epic E2` selects only E2 rows.
- [ ] **Step 2: Implement** `measure`, `--epic` and the extra lines in `render`.
- [ ] **Step 3: Write every scenario of spec §10 that does not need a Batch**, so each has a "before" result: F1, F2, F3, F4, F5a (broker restart), F5b (queue emptied), F6a (Postgres down mid-step), F6b (down at the finish), F7a (MinIO), F7b (vectors), F8a (429), F8b (timeouts), F8c (service out for longer than all quick attempts), F9a (OCR 400), F9b (401), F10, F11a (a step that always raises), F11b (a step that kills its worker), F12, F13a (20 uploads), F14, F15 (a worker container paused past its lease, then resumed), F16, F17 (2 APIs, relays and workers, one of each killed), F20, F21. Each states the outcome in spec §10 and ends with:

```python
def assert_clean(c, azure, doc_id):
    assert c.count("stage_run", doc_id=doc_id, status="running") == 0
    assert c.duplicates("financial_fact", doc_id) == 0
    assert set(azure.vectors_of(doc_id)) == set(c.chunk_ids(doc_id))
```

- [ ] **Step 4: Add P1**, 10 Reports without faults, recording `reports_per_minute` and `p95_report_seconds` as the median of 3 runs, with fake delays of 0.05 s per model call and 1 s per OCR.
- [ ] **Step 5: Mark scenarios that fail today** `xfail(strict=True, reason="E2 Task N")` naming the task that fixes them, so CI stays green and each later task must remove its marks. The report counts an expected failure as failed.
- [ ] **Step 6: Record the baseline.** `uv run --directory backend python ../scripts/failure_matrix.py run --epic E2 --out ../eval-runs/failure-matrix`, then copy the JSON and Markdown to `docs/operations/failure-matrix/`. Expected: P0 and P1 pass; several F rows fail. Do not change product code to improve it.
- [ ] **Step 7: Commit** `test(processing): failure scenarios and baseline before E2`

---

## Stage 2: Leased steps

### Task 3: Processing runs and planning

**Files:**
- Create: `backend/alembic/versions/0041_processing_runs.py`, `modules/documents/pipeline/planning.py`, `modules/documents/repositories/steps.py`, `modules/documents/services/processing.py`
- Modify: `modules/documents/models.py`, `modules/documents/repositories/registry.py` (`completed_history`, `_latest_stage_runs`), `modules/documents/__init__.py`
- Test: `backend/tests/unit/documents/test_planning.py`, `backend/tests/integration/documents/test_processing_requests.py`

**Interfaces:**
- Produces:

```python
# planning.py (pure)
def run_plan(resolver: DagResolver, history: RunHistory, from_stage: str) -> frozenset[str]
def ready_steps(resolver: DagResolver, history: RunHistory, *, plan: frozenset[str],
                open_steps: frozenset[str], stopped: frozenset[str]) -> list[str]

# repositories/steps.py
class StepRepository:
    async def open_run(self, doc_id: str) -> ProcessingRun | None
    async def queue_step(self, *, run_id: str, doc_id: str, stage: str, attempt: int = 1,
                         delay_seconds: float = 0, correlation_id: str = "") -> str

# services/processing.py
@dataclass(frozen=True)
class RequestedRun: run_id: str; created: bool; step_ids: tuple[str, ...]
async def request_processing(s: AsyncSession, resolver: DagResolver, *, doc_id: str,
    from_stage: str, requested_by: str | None = None, correlation_id: str = "",
    retry_of: str | None = None) -> RequestedRun
async def settle_run(s: AsyncSession, resolver: DagResolver, run_id: str) -> tuple[str, ...]
```

- `processing_run`: `id`, `doc_id` (FK, `ON DELETE SET NULL`), `filename`, `requested_by`, `from_stage`, `plan` (JSON list), `retry_of`, `correlation_id`, `requested_at`, `finished_at`, `outcome` (CHECK `complete|with_gaps|stopped|cancelled`), `gaps` (JSON), `cost_inr` (`Numeric(12,4)`, default 0). Unique index `uq_processing_run_open` on `doc_id` where `finished_at is null`.
- `stage_run` gains the spec §4.1 columns, all nullable except `attempt` (default 1) and `rerun_requested` (default false). `input_hash` and `stage_version` become nullable. Unique index `uq_stage_run_open` on `(doc_id, stage_name)` where `status in ('queued','running') and processing_run_id is not null`.

- [ ] **Step 1: Write failing planning tests** on a small DAG `a → b, c → d(b, c)`:

```python
def test_a_fan_in_is_ready_once_after_its_last_input(): ...      # b done, c open: []; both done: ["d"]
def test_an_open_or_stopped_step_is_not_ready(): ...
def test_steps_outside_the_plan_are_never_ready(): ...           # a new step on an old Report
def test_a_step_whose_input_changed_while_it_ran_is_ready_again(): ...
def test_the_plan_covers_repairs_and_what_follows_them(): ...    # run_plan ⊇ plan(from) ∪ plan(repair)
```

- [ ] **Step 2: Implement `planning.py`.** Ready means: in `plan`, in `resolver.unsettled(history)`, no dependency in `unsettled`, not open, not stopped. Order by `resolver.topological_order()`.
- [ ] **Step 3: Write failing integration tests**: a request creates one run and one queued row; a second request while open returns the same `run_id` with `created=False`; two concurrent requests create one run; a request for a `running` step sets `rerun_requested`; `settle_run` closes a run with nothing ready or open; `completed_history` uses `coalesce(started_at, created_at)` as `began_at`.
- [ ] **Step 4: Write migration 0041**, the models, `StepRepository` and `processing.py`. `request_processing` takes `lock_document` first. It queues `from_stage` even when it is settled, plus `resolver.repairs(history, from_stage)`. The migration also sets the pre-existing `running` rows to `failed` with `error_kind='interrupted'`.
- [ ] **Step 5: Run** the two test files, `test_migrations.py` and `test_stage_readiness.py`. Expected: PASS.
- [ ] **Step 6: Commit** `feat(processing): Processing runs and step planning`

### Task 4: Claim, run and finish a leased step

**Files:**
- Create: `modules/documents/pipeline/step.py`
- Modify: `modules/jobs/leases.py`, `modules/jobs/__init__.py`, `modules/documents/repositories/steps.py`, `modules/documents/pipeline/run.py`
- Test: `backend/tests/integration/documents/test_leased_steps.py`, `backend/tests/unit/jobs/test_lease_thread.py`

**Interfaces:**
- Consumes: Task 3.
- Produces:

```python
# jobs/leases.py -- renews from its own thread and event loop, because step bodies block theirs
class LeaseThread:
    def __init__(self, renew: Callable[[AsyncSession], Awaitable[None]], *,
                 database_url: str, lease_seconds: int) -> None
    def __enter__(self) -> "LeaseThread"; def __exit__(self, *exc: object) -> None
    lost: bool
    def safe(self) -> bool            # renewed within 2/3 of the lease (monotonic clock)
    def check(self) -> None           # raises LeaseLost unless safe()
    def run(self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T   # one transaction, from sync code

# repositories/steps.py
@dataclass(frozen=True)
class ClaimedStep: id: str; run_id: str; doc_id: str; stage: str; attempt: int; correlation_id: str
    async def claim(self, step_id: str, token: str) -> ClaimedStep | None
    async def renew(self, step_id: str, token: str) -> None                       # LeaseLost
    async def finish(self, step_id: str, token: str, *, output_hash: str, artifact_key: str,
                     gaps: Mapping[str, object] | None = None) -> None            # LeaseLost
    async def fail(self, step_id: str, token: str | None, *, kind: str, error: str) -> None

# pipeline/step.py
async def run_step(step_id: str, *, session_factory, store, registry, resolver, services,
                   database_url: str, lease_seconds: int, azure_model: str = "") -> tuple[str, ...]
    # returns the ids of steps queued by the finish; () when nothing was claimed
```

- [ ] **Step 1: Write failing tests**

```python
async def test_five_deliveries_run_the_body_once(): ...
async def test_finishing_queues_the_next_steps_in_the_same_transaction(): ...  # a failure injected before commit leaves neither
async def test_a_blocking_body_keeps_its_lease(): ...          # body does time.sleep(3 * lease); heartbeat still fresh
async def test_a_worker_that_lost_its_lease_writes_nothing(): ...  # no artifact put, no finish, returns ()
async def test_a_rerun_request_during_the_run_queues_it_again(): ...
async def test_a_result_already_stored_is_reused(): ...
async def test_finishing_waits_out_a_short_database_outage(): ...   # TcpProxy down 5 s, lease 30 s
def test_lease_time_is_the_databases(): ...  # renew/claim SQL use func.now()/clock_timestamp(); no Python datetime is bound
```

- [ ] **Step 2: Run them.** Expected: FAIL, names missing.
- [ ] **Step 3: Implement `LeaseThread`**, with its own engine of one connection, disposed on exit.
- [ ] **Step 4: Extract the shared body** from `run.py` into `execute_body(...)`: compute the key, cache check, run, `validate_finite`, store, usage. `run_stage` keeps its signature and behaviour for the 40 or so tests that call it, and both use `execute_body`.
- [ ] **Step 5: Implement `run_step`.** Claim and key are computed under `lock_document`. `lease.check()` runs before the body, before storing and in the finish. The finish transaction does `finish`, then `settle_run`, then commits; on a connection error it retries every second while `lease.safe()`. The long advisory-lock session is not used here.
- [ ] **Step 6: Run** the new tests plus `test_run_stage.py`, `test_stage_readiness.py`. Expected: PASS.
- [ ] **Step 7: Commit** `feat(processing): run steps under a lease`

### Task 5: Dispatch from Postgres, sweep, repair, and switch over

**Files:**
- Create: `modules/documents/services/dispatching.py`
- Modify: `workers/tasks.py`, `workers/app.py`, `workers/composition.py`, `lifespan.py`, `cli/agent.py`, `cli/mirror.py`, `modules/retrieval/cli.py` and its graph command, `modules/jobs/dispatch.py`, `modules/jobs/dependencies.py`, `modules/documents/router.py`, `modules/companies/routers/companies.py`, `modules/companies/services/{filings,resolution}.py`, `core/config.py`, `docker/compose.yml` (restart policy on `api`, `worker`, `agent-worker`)
- Test: `backend/tests/integration/documents/test_dispatching.py`; update `test_run_stage_chaining.py`, `test_cli_stage_task_wiring.py`

**Interfaces:**
- Consumes: Tasks 3 and 4.
- Produces:

```python
@dataclass(frozen=True)
class DispatchLimits:
    total: int = 2; resend_after_seconds: int = 300
    time_limits: Mapping[str, int] = {"ocr": 1800, "semantic": 14400}; default_time_limit: int = 3600
class StepSender(Protocol):
    def apply_async(self, args: list[object], kwargs: dict[str, object], *, queue: str, time_limit: int) -> object: ...
async def dispatch_due(session_factory, sender: StepSender, limits: DispatchLimits) -> int
async def sweep_lost_steps(s: AsyncSession, lease_seconds: int) -> int     # a StaleSweeper
async def repair_runs(session_factory, resolver: DagResolver) -> int
class StepDispatcher:                       # app.state.dispatcher, DispatcherDep
    async def flush(self) -> None           # dispatch_due; never raises
```
- Task `fdi.run_step(step_id: str, correlation_id: str = "")`, `ignore_result=True`.

- [ ] **Step 1: Write failing tests**

```python
async def test_an_upload_and_its_first_step_commit_together(): ...     # broker down: 201, queued ocr row exists, the relay sends it
async def test_no_more_than_the_limit_is_in_flight(): ...              # 10 queued, limit 2 -> 2 sent, counted over running + sent-unclaimed
async def test_two_dispatchers_do_not_exceed_the_limit(): ...
async def test_an_unclaimed_message_is_sent_again_after_five_minutes(): ...
async def test_a_stale_step_is_failed_and_queued_again(): ...          # worker_lost, attempt 2, same transaction
async def test_a_step_past_its_time_limit_is_timed_out(): ...
async def test_repair_queues_a_step_that_was_lost(): ...               # delete the queued row by hand
async def test_repair_ignores_reports_without_an_open_run(): ...
async def test_a_legacy_message_becomes_a_request(): ...               # fdi.run_stage(doc, stage)
```

- [ ] **Step 2: Implement `dispatching.py`.** Take `pg_advisory_xact_lock` per lane, count in-flight steps, select due rows by `available_at, created_at` with `FOR UPDATE SKIP LOCKED`, publish, stamp `dispatched_at`, commit. Until Task 7, a lost step retries up to 3 attempts, then stays failed.
- [ ] **Step 3: Switch every entry point** to `request_processing` inside the caller's transaction, then `await dispatcher.flush()` after commit. For uploads, call it in `upload_into_company`'s `on_created` chain, so the document, Audit event and queued `ocr` commit together. `backfill_companies` requests `issuer` instead of calling `run_stage`. `POST /documents` still only stores. `/ping-job` requests `ping`.
- [ ] **Step 4: `fdi.run_step`** calls `run_step`, then `dispatch_due`. `fdi.run_stage` stays for one release and only calls `request_processing`.
- [ ] **Step 5: Relay:** every tick `dispatch_due`; register `sweep_lost_steps` in `composition.py` after the API-job sweeper; `repair_runs` every 300 s when `FDI_REPAIR_CHECK_ENABLED` (default true).
- [ ] **Step 6: Add `fdi-agent close-open-steps`**: marks open rows `failed`/`interrupted`, closes open runs as `stopped`, and prints the Report ids. This is the rollback command.
- [ ] **Step 7: Remove the `xfail` marks** for F1, F5a, F5b, F6a, F6b, F10, F11b, F12, F13a, F15 and F17.
- [ ] **Step 8: Run** the integration files above and the E2 harness. Expected: those rows PASS; P1 within 5% of the baseline.
- [ ] **Step 9: Commit** `feat(processing): dispatch, recover and repair steps from Postgres`

### Task 6: Filing and facts as steps

**Files:**
- Create: `modules/companies/stages/company_link.py`, `modules/facts/stages/facts.py`
- Modify: both `stages/__init__.py`, `modules/documents/pipeline/{stage,step}.py`, `modules/documents/services/processing.py`, `workers/tasks.py` (remove the inline filing and projection), `modules/research/routers/reports.py`, `modules/companies/services/registry.py` (`stages_total`)
- Test: `backend/tests/integration/facts/test_facts_step.py`, `backend/tests/integration/companies/test_company_link_step.py`

**Interfaces:**
- Produces: `CompanyLinkStage(name="company_link", version=1, deps=("issuer",), effect=True)` returning `{"schema_version": 1, "company_id", "link_status", "reason"}`; `FactsStage(name="facts", version=1, deps=("fog_reason", "company_link"), effect=True)` returning `{"schema_version": 1, "status", "reason", "observations"}`, with gap `{"awaiting_confirmation": true}` when that is why nothing was stored.
- `effect=True` means: always runs, its receipt is stored under a key that includes the step id, and `services` gains `session_factory` and `store`.

- [ ] **Step 1: Write failing tests**

```python
async def test_facts_are_stored_after_both_inputs(): ...
async def test_a_failed_projection_is_a_failed_step(): ...            # not only a log line
async def test_awaiting_confirmation_finishes_with_that_gap(): ...
async def test_confirming_the_company_requests_facts(): ...
async def test_a_correction_during_the_step_wins(): ...               # F21; remove its xfail
async def test_an_old_report_can_be_corrected_without_paid_steps(): ...  # no Processing run before; fake clients count 0 calls
```

- [ ] **Step 2: Implement the stages** around `resolve_and_commit` and `project_document`.
- [ ] **Step 3: An explicitly requested effect step is queued at once** and does not wait for unsettled inputs. It needs only a completed run of each input that produces an artifact. If `fog_reason` is being rebuilt, its finish makes `facts` ready again.
- [ ] **Step 4: Replace `_reproject`** with `request_processing(from_stage="facts")` in the correction's own transaction. Keep `fdi.project_facts` for `fdi-facts backfill` and queued messages.
- [ ] **Step 5: `stages_total` counts** the Processing run's plan, or, for a Report without one, the stages excluding the two new ones, so old Reports do not become incomplete.
- [ ] **Step 6: Run** `tests/integration/facts`, `tests/integration/companies`, F21. Expected: PASS.
- [ ] **Step 7: Commit** `feat(processing): file and project Reports as recoverable steps`

---

## Stage 3: Failures

### Task 7: Failure kinds, retries and stopping

**Files:**
- Create: `modules/documents/pipeline/failures.py`
- Modify: `pipeline/step.py`, `services/{processing,dispatching}.py`, `core/config.py`
- Test: `backend/tests/unit/documents/test_failures.py`, `backend/tests/integration/documents/test_step_retries.py`

**Interfaces:**
- Produces:

```python
class FailureKind(StrEnum): RATE_LIMITED, UNAVAILABLE, WORKER_LOST, TIMED_OUT, RESOURCE,
    MISSING_INPUT, REFUSED, UNCERTAIN_CHARGE, CODE_ERROR, INTERRUPTED
class Service(StrEnum): AZURE_OCR, AZURE_OPENAI, OBJECT_STORE, VECTOR_STORE
class StepFailure(Exception):
    def __init__(self, kind: FailureKind, message: str, *, service: Service | None = None,
                 retry_after: float | None = None) -> None
@dataclass(frozen=True)
class Failure: kind: FailureKind; service: Service | None; retry_after: float | None; detail: str
def classify(exc: BaseException, stage: str) -> Failure
def retry_delay(f: Failure, attempt: int, *, rand: Callable[[], float]) -> float | None   # None: stop
def public_message(kind: FailureKind, stage: str, attempts: int) -> str
```

- [ ] **Step 1: Write table-driven unit tests** for `classify`: `ModelCallFailed` by `reason` (`retry_after_too_long` is `rate_limited`), OpenAI 401/403/404 and Azure 400/401 as `refused`, S3 `NoSuchKey` as `missing_input`, urllib3 connection errors and other S3 5xx as `unavailable`/`OBJECT_STORE`, `MilvusException` as `unavailable`/`VECTOR_STORE`, `MemoryError` and ONNX allocation errors as `resource`, `KeyError` as `code_error`. For `retry_delay`: the exact attempt limits; ceilings of 30, 120, 480 and 900 s; never below `retry_after`; `None` at the limit.
- [ ] **Step 2: Implement `failures.py`** (pure; match third-party exceptions by class name or an attribute, not by importing them, if the import contract forbids it).
- [ ] **Step 3: Write failing integration tests**: a retry is a new queued row with `available_at` set and no worker waiting; `refused` never retries; at the limit the run closes `stopped`, unless search or facts are usable; a stopped step does not stop unrelated steps; a missing artifact rebuilds its producer once if that producer is not `ocr`, `semantic` or `fog_mapping`, else stops (Task 9 widens this).
- [ ] **Step 4: Implement** in `step.py`, `sweep_lost_steps` and `settle_run`, which now decides the outcome: usable = `index` or `facts` has a completed, non-empty result.
- [ ] **Step 5: Remove `xfail`** from F8a, F8b, F9a, F9b, F11a. F14's free case passes here; its paid case stays `xfail` until Task 9.
- [ ] **Step 6: Run and commit** `feat(processing): retry by kind of failure, then stop with a reason`

### Task 8: Circuit breakers

**Files:**
- Create: `backend/alembic/versions/0042_service_health.py`, `modules/documents/repositories/health.py`
- Modify: `models.py`, `pipeline/step.py`, `services/dispatching.py`, `core/config.py`
- Test: `backend/tests/integration/documents/test_service_health.py`

**Interfaces:**
- Produces: `ServiceHealth(service PK, state 'closed'|'open'|'testing', failures, retry_at, cooldown_seconds, unavailable_since, test_step_id, last_error)`;

```python
class HealthRepository:
    async def succeeded(self, service: Service) -> None
    async def failed(self, service: Service, *, retry_after: float | None, error: str) -> bool  # True when now open
    async def blocked(self) -> dict[Service, HealthView]
    async def take_test(self, service: Service, step_id: str) -> bool
STEP_SERVICE: Mapping[str, Service]   # ocr->AZURE_OCR, semantic & fog_mapping->AZURE_OPENAI, index->VECTOR_STORE
```

- [ ] **Step 1: Write failing tests**: opens on the third failure in a row and not when a success falls between; opens at once for a wait over 60 s; while open, its steps are not dispatched and keep their `attempt`, and other steps are; one test step goes out after 30 s; a failed test doubles the wait up to 600 s and uses no attempt; a success closes it; a lost test step does not leave it `testing`; after 24 h waiting steps stop as `unavailable`; `OBJECT_STORE` open blocks every step; with `FDI_CIRCUIT_BREAKERS_ENABLED=false` nothing is blocked.
- [ ] **Step 2: Implement.** Row-lock the service row for every change.
- [ ] **Step 3: Remove `xfail`** from F7a, F7b, F8c; assert that `attempt` stays at or below 3 throughout.
- [ ] **Step 4: Measure** F7a, F7b, F8c and one 30-minute simulated outage with 10 Reports, breakers on and off, recording `reports_needing_retry` for each. If "on" is not better, tell the user before removing it.
- [ ] **Step 5: Run and commit** `feat(processing): circuit breakers shared by all workers`

---

## Stage 4: Never paying twice

### Task 9: Saved model answers and `semantic`

**Files:**
- Create: `backend/alembic/versions/0043_paid_answers.py`, `shared/llm/paid.py`, `modules/documents/repositories/paid.py`, `modules/documents/services/paid_calls.py`
- Modify: `modules/documents/stages/semantic.py`, `pipeline/step.py`
- Test: `backend/tests/integration/documents/test_paid_answers.py`, `test_semantic_stage.py`

**Interfaces:**
- Produces:

```python
# shared/llm/paid.py (pure)
class PaidCaller(Protocol):
    final_attempt: bool
    def call(self, *, source: str, request: Mapping[str, object], meta: CallMeta,
             fn: Callable[[], T], usage_of: Callable[[T], LlmCallUsage | None],
             dump: Callable[[T], object], load: Callable[[object], T]) -> T: ...
class DirectCalls:   # no database: calls fn and records to a UsageAccumulator; used when no caller is injected
class StepYield(Exception): reason: str        # "paused" | "spending_limit"
class CallTally:     # shared rule for steps made of many calls
    def failed(self, item: str, *, temporary: bool, refused: bool) -> None   # raises after 3 temporary in a row
    def succeeded(self) -> None
    def gaps(self) -> list[str]                                              # raises if temporary failures remain and not final
```
- `paid_answer`: `id`, `doc_id` (FK `ON DELETE CASCADE`), `stage_name`, `request_hash`, `answer` (`sa.JSON`), `created_at`; unique `(doc_id, stage_name, request_hash)`. `request_hash` covers prompt version and hash, model, deployment, temperature and `request`.

- [ ] **Step 1: Write failing tests**

```python
async def test_an_answer_and_its_cost_commit_together(): ...      # llm_usage_event row and processing_run.cost_inr
async def test_a_killed_semantic_step_repeats_at_most_one_call(): ...   # F2
async def test_a_new_prompt_version_is_asked_again(): ...
async def test_no_call_starts_once_the_lease_is_unsafe(): ...
async def test_a_content_filter_refusal_becomes_a_named_gap(): ...
async def test_an_outage_never_becomes_a_gap(): ...               # 3 temporary failures in a row raise, even on the final attempt
async def test_one_call_still_failing_on_the_final_attempt_is_a_gap(): ...
async def test_more_than_five_percent_failed_stops_semantic(): ...
```

- [ ] **Step 2: Implement `PaidCalls`** over `LeaseThread.run` and inject it as `services["paid_calls"]`. The answer, usage row and cost are one transaction; `INSERT … ON CONFLICT DO NOTHING`, then return the stored answer.
- [ ] **Step 3: Use it in `SemanticStage`** with `request={"heading", "snippet"}`. The body and stage version stay the same when nothing failed, so existing keys still match. The step's `gaps` become `{"sections": [headings]}`.
- [ ] **Step 4: Widen `missing_input`**: `semantic` and `fog_mapping` are rebuilt automatically only when the Report has saved answers covering the last completed run (count of answers at least the calls that run made); otherwise stop. Remove F14's last `xfail`.
- [ ] **Step 5: Progress rule:** a lost step whose Report gained a `paid_answer` for that step since `started_at` is requeued with `attempt=1`.
- [ ] **Step 6: Remove `xfail`** from F2; assert `repeated_paid_calls <= 1`. Run and commit `feat(processing): save every paid answer as it arrives`

### Task 10: `fog_mapping` gaps and filling them

**Files:**
- Modify: `modules/facts/stages/fog_mapping.py`, `pipeline/step.py`, `services/processing.py`
- Test: `backend/tests/integration/facts/test_fog_mapping_gaps.py`

**Interfaces:**
- Consumes: `PaidCaller`, `CallTally`.
- Produces: gaps `{"line_groups": [{"basis", "title"}]}`; `stage_run.gaps` non-null makes a step re-runnable by Retry.

- [ ] **Step 1: Write failing tests**: a temporary failure is retried and is not saved as final; a refused unit is a gap and the other units keep their mapping; a Retry asks only the failed units, stores under a new key and makes `fog_reason` and `facts` run again; without failures the artifact is byte-identical to today's for the existing fixtures.
- [ ] **Step 2: Implement.** `_resolve_unit` calls through `paid_calls`. Retrying a step with gaps adds `fill:<count of earlier done runs>` to its input-hash material, so the earlier result is neither reused nor overwritten.
- [ ] **Step 3: Run** the facts suites and commit `fix(facts): repeat failed mapping calls instead of storing them as final`

### Task 11: OCR operations

**Files:**
- Create: `backend/alembic/versions/0044_ocr_operations.py`, `modules/documents/services/ocr_operations.py`
- Modify: `infrastructure/ocr/azure.py`, `modules/documents/ports/ocr.py`, `modules/documents/stages/ocr.py`, `pipeline/step.py`, `modules/usage/{models,repository}.py`, `pyproject.toml` (`pypdf`)
- Test: `backend/tests/unit/test_azure_ocr_client.py`, `backend/tests/integration/documents/test_ocr_operations.py`

**Interfaces:**
- Produces:

```python
class OcrUncertain(Exception): ...                 # sent, but no reply
class AzureOcrClient:
    def submit(self, pdf: bytes) -> str            # continuation token; retry_total=0
    def collect(self, token: str, *, timeout_s: float) -> Mapping[str, object]
    def analyze(self, pdf: bytes) -> Mapping[str, object]   # submit + collect, unchanged for callers
class OcrOperations:
    def analyze(self, pdf: bytes) -> Mapping[str, object]
    async def collected(self, s: AsyncSession) -> None      # inside the finish transaction
def count_pages(pdf: bytes) -> int | None
```
- `ocr_operation`: `id`, `doc_id` (FK cascade), `stage_run_id`, `state` (`submitting|accepted|collected|uncertain|expired`), `token` (Text), `pages`, `submitted_at`, `updated_at`. `ocr_usage_event` gains `uncertain` (default false).

- [ ] **Step 1: Write failing client tests**: a 503 on submit is not resent by the SDK; a read timeout on submit raises `OcrUncertain`; a refused connection raises a connection error, not `OcrUncertain`; `collect` stops at `timeout_s`; a token survives a new client.
- [ ] **Step 2: Write failing service tests**: a kill after `accepted` collects without a second submit (F3); a leftover `submitting` row is recorded `uncertain` with an estimated charge and submitted once more (F4); a second uncertain result stops with `uncertain_charge`; a person's Retry allows one more; an operation older than 24 h from `submitted_at` is `expired` and follows the same rule; a collect timeout is `unavailable` and the next attempt collects; usage, cost and `collected` commit with the finish.
- [ ] **Step 3: Implement.** Count uncertain and expired operations created since the latest run with `retry_of` set, or all of them if there is none; more than 1 stops. `count_pages` returns `None` for encrypted or unreadable files.
- [ ] **Step 4: Remove `xfail`** from F3 and F4 (which uses `drop="after"` on submit). Run and commit `feat(ocr): record the operation so OCR is never silently paid twice`

### Task 12: Clean search entries, and deletion during processing

**Files:**
- Modify: `modules/retrieval/{ports/vector,infrastructure/milvus,stages/index}.py`, `modules/documents/repositories/documents.py`, `modules/companies/services/filings.py`, `pipeline/step.py`
- Test: `backend/tests/integration/retrieval/test_index_enrichment.py`, `backend/tests/integration/companies/test_delete_during_processing.py`

**Interfaces:**
- Produces: `VectorStore.delete_missing(doc_id: str, keep: Collection[str]) -> int`.

- [ ] **Step 1: Write failing tests**: after a re-chunk, entries not in the current chunks are gone; the upsert happens before the delete, so search is never empty; deleting a Report during a step closes its run `cancelled` with `cost_inr` and `filename` kept, removes its steps, answers, operations and entries, and the running step ends without an error or a late write to MinIO or the vector store (F20).
- [ ] **Step 2: Implement.** `delete()` takes `lock_document`, closes the run, then deletes as today. `run_step` treats a missing row as `LeaseLost`. After storing, a step that finds its row gone deletes the artifact it just wrote, and `index` deletes the Report's entries.
- [ ] **Step 3: Remove `xfail`** from F20. Run and commit `fix(processing): leave nothing behind after a re-chunk or a deletion`

---

## Stage 5: What people see

### Task 13: Status and Retry API

**Files:**
- Create: `modules/documents/repositories/status.py`, `modules/documents/services/status.py`
- Modify: `modules/documents/{router,schemas}.py`, `api/router.py`, `modules/companies/{schemas,presenters}.py`, `modules/companies/services/{registry,reports}.py`, `modules/audit` action list
- Test: `backend/tests/unit/documents/test_status.py`, `backend/tests/integration/documents/test_processing_api.py`

**Interfaces:**
- Produces: `ProcessingOut` on `ReportOut.processing` and at `GET /api/v1/reports/{doc_id}/processing`:

```python
class ProcessingOut(BaseModel):
    state: Literal["waiting","processing","retrying","waiting_for_service","finished","with_gaps","stopped"]
    message: str
    search: Literal["ready","not_ready"]; figures: Literal["ready","incomplete","needs_confirmation","not_ready"]
    updating: bool
    steps_done: int; steps_total: int; ahead: int | None
    step: str | None; progress: ProgressOut | None          # {done, total} of the current model step
    attempt: int | None; max_attempts: int | None; next_attempt_at: datetime | None
    gaps: list[str]; can_retry: bool; retry_cost_inr: float | None; cost_inr: float
    steps: list[StepOut]                                    # name, status; replaces the frontend's copy
```
- `POST /api/v1/reports/{doc_id}/processing/retry` → 202 `ProcessingOut`; 409 when nothing needs retrying or a held Batch owns the run; 429 after 20 a day (`retries` quota bucket). Audited as `report.processing_retried`.
- `async def retry_processing(s, resolver, *, doc_id: str, user_id: str) -> RequestedRun`.

- [ ] **Step 1: Write unit tests** with one case per row of the spec §9 table, using its exact sentences, plus: reprocessing a finished Report keeps `search="ready"` with `updating=true`; a stopped update says "Update failed. Earlier results are still in use"; Awaiting confirmation gives `figures="needs_confirmation"` and `with_gaps`; an old Report without a run derives its state from its steps and stored facts.
- [ ] **Step 2: Implement `status.py`** as a pure `report_status(facts: StatusFacts, now: datetime) -> ProcessingOut` over one repository read that also takes a list of Reports, so the Company page makes no query per Report. The projection state of old Reports is read from facts' table inside `repositories/status.py`, as the import contract allows.
- [ ] **Step 3: Write failing API tests**: retry repeats only failed, stopped and gap steps; two simultaneous retries give one run; the raw error appears only for an admin; `processing_status` keeps its three values and is `ready` whenever `index` has ever succeeded.
- [ ] **Step 4: Implement**, regenerate the API snapshots, run and commit `feat(processing): say what happened to a Report, and retry it`

### Task 14: Status and Retry on screen

**Files:**
- Create: `frontend/lib/processing.ts`, `frontend/components/processing/ReportProcessing.tsx` with tests
- Modify: `frontend/components/companies/{AddFilingDrawer,CompanyFilings,CompanyOverview}.tsx`, `frontend/components/companies/list/{data.ts,CompanyPreview.tsx}`, `frontend/lib/stages.ts` and its users in `lib/fog.ts`, `lib/api.ts`
- Create: `frontend/e2e/report-processing.spec.ts`

**Interfaces:**
- Consumes: `ProcessingOut` from the generated types.
- Produces: `useProcessing(docId)`, polling every 2 s while running, 15 s while `retrying` or `waiting_for_service`, and stopping when settled; `<ReportProcessing docId compact?>`.

- [ ] **Step 1: Write component tests** for all seven states, loading, a failed request, a Retry that costs money (shows "Repeats OCR, about INR 336" and asks first) and a double click (one request).
- [ ] **Step 2: Implement** with the existing `StatusPill` and design tokens. Replace `ReadingProgress`.
- [ ] **Step 3: Delete the copied step list** in `lib/stages.ts`; the step view uses `steps` from the API.
- [ ] **Step 4: Browser journey** against the Task 1 cluster: upload → processing → finished; and OCR refused → Stopped with its reason → Retry.
- [ ] **Step 5: Run** `corepack pnpm run lint`, `typecheck`, `check:api`, `vitest run`, `build`, and the spec. Commit `feat(ui): clear processing status and Retry`

### Task 15: Stopped steps and alerts for admins

**Files:**
- Modify: `modules/documents/{router,schemas}.py`, `modules/agents/runtime/ops.py`, `core/config.py`, `frontend/lib/navigation.ts`
- Create: `frontend/app/processing/page.tsx`, `frontend/components/processing/StoppedSteps.tsx`
- Test: `backend/tests/integration/documents/test_stopped_steps_api.py`, an `ops` alert test, a component test

**Interfaces:**
- Produces: `GET /api/v1/processing/stopped?kind=&cursor=` and `GET /api/v1/processing/services`, both `require_admin`; `POST /api/v1/processing/stopped/retry` with `{"step_ids": [...]}` or `{"kind": "..."}`, at most 100 Reports; alerts `stopped_steps`, `service_unavailable`, `processing_backlog`.

- [ ] **Step 1: Write failing tests**: 403 for an Invitee on each route; the technical error is included; retrying one kind creates one run per Report and an Audit event each; only the latest attempt of a step that has not since succeeded is listed; each alert fires and clears. The alert queries go through documents' public functions, since `agents` may not read its services.
- [ ] **Step 2: Implement** the routes, alerts, and an admin "Processing" page with the Stopped steps list and service states, covering empty, loading, partial and error states.
- [ ] **Step 3: Run and commit** `feat(processing): admins can see and retry stopped steps`

---

## Stage 6: Batches

### Task 16: Create, fill, start, pause and resume a Batch

**Files:**
- Create: `backend/alembic/versions/0045_processing_batches.py`, `modules/documents/repositories/batches.py`, `modules/documents/services/batches.py`
- Modify: `models.py`, `services/{processing,dispatching,paid_calls}.py`, `modules/documents/{router,schemas}.py`, `modules/companies/routers/companies.py`, audit action list
- Test: `backend/tests/integration/documents/test_batches.py`

**Interfaces:**
- Produces: `processing_batch`: `id`, `name`, `owner_id`, `status` (`draft|running|paused|finished`), `pause_reason` (`person|spending_limit`), `spending_limit_inr` (NOT NULL, > 0), `created_at`, `started_at`, `finished_at`; `processing_run.batch_id`.
- Routes, all `require_admin` and audited: `POST /api/v1/batches`, `GET /api/v1/batches`, `GET /api/v1/batches/{id}`, `POST …/reports` `{"doc_ids": [...]}`, `DELETE …/reports/{doc_id}` (draft only), `POST …/start|pause|resume`, `PATCH …` (name, limit), `POST …/reports/{doc_id}/retry`. The company upload gains the form field `batch_id`.
- `BatchOut`: counts by outcome, `spent_inr`, `spending_limit_inr`, and per Report: status, minutes, cost, failures.
- `request_processing(..., batch_id: str | None = None)`; raises `HeldByBatch(name)`.

- [ ] **Step 1: Write failing tests**

```python
async def test_nothing_runs_until_the_batch_starts(): ...
async def test_a_batch_upload_skips_the_daily_limit_and_needs_an_admin(): ...
async def test_a_held_report_only_fills_what_is_missing(): ...    # finished paid steps are not repeated after a prompt change
async def test_a_complete_or_busy_report_is_refused_with_the_reason(): ...
async def test_an_ordinary_request_on_a_held_run_names_the_batch(): ...   # 409
async def test_pause_stops_semantic_after_its_current_call(): ... # StepYield: same row, same attempt, back to queued
async def test_an_ordinary_upload_goes_before_batch_steps(): ...  # and one slot stays free when the limit is 2
async def test_a_stopped_report_does_not_stop_the_batch(): ...
async def test_retry_from_the_batch_reopens_it_and_spends_its_money(): ...
async def test_retry_from_the_report_page_does_not(): ...
```

- [ ] **Step 2: Implement.** For a held Report the plan is its unfinished, stopped and gap steps plus `resolver.plan` of each. `dispatch_due` orders by `batch_id is not null, available_at`, skips held Batches and limits Batch steps to `max(1, limit - 1)`. `settle_run` finishes the Batch when its last run closes.
- [ ] **Step 3: Add F18 and F13b** (an ordinary upload during a Batch). Run and commit `feat(processing): Batches with pause and resume`

### Task 17: The spending limit

**Files:**
- Modify: `services/{paid_calls,ocr_operations,batches,dispatching}.py`
- Test: `backend/tests/integration/documents/test_batch_spending.py`

**Interfaces:**
- Produces: `async def batch_room(s, batch_id) -> Decimal` = limit − recorded cost − estimates of `submitting`/`accepted` OCR operations; `async def estimate_inr(s, doc_ids) -> Decimal`, also returned as `BatchOut.estimated_ocr_inr`.

- [ ] **Step 1: Write failing tests**: no paid call starts at or past the limit; two workers overspend by at most one call each; OCR does not start if its estimate would pass the limit; an unreadable page count is costed at 500 pages; uncertain charges count; free steps continue while paused by the limit; raising the limit and resuming continues without repeating a paid call; deleting a Report does not lower `spent_inr`; a limit at or below what is spent refuses Resume with a clear message.
- [ ] **Step 2: Implement.** Reserve OCR under a row lock on the Batch. Reaching the limit sets `paused`/`spending_limit` once and raises `StepYield`.
- [ ] **Step 3: Add F19.** Run and commit `feat(processing): stop a Batch at its spending limit`

### Task 18: Batch screen

**Files:**
- Create: `frontend/components/processing/{BatchList,BatchDetail,NewBatch}.tsx`, `frontend/app/processing/[batchId]/page.tsx`, `frontend/e2e/batch.spec.ts`
- Modify: `frontend/app/processing/page.tsx` (tabs Batches and Stopped steps), `frontend/lib/{processing,navigation}.ts`

- [ ] **Step 1: Write component tests**: the spec §7 states; empty, loading, partial and error; Start disabled without a Report or a limit; the estimate shown before Start; "Paused: spending limit reached" offers raising the limit; Pause and Resume send one request each.
- [ ] **Step 2: Implement** following the layout in spec §9. Invitees do not see the section, and the route shows the existing not-allowed state.
- [ ] **Step 3: Browser journey:** create a Batch with 3 PDFs, start, pause, resume, finish with one stopped Report.
- [ ] **Step 4: Run the frontend checks and commit** `feat(ui): Batch screen for admins`

---

## Stage 7: State and requests

### Task 19: Daily quotas in Postgres

**Files:**
- Create: `backend/alembic/versions/0046_daily_quota.py`
- Modify: `modules/usage/{models,repository,__init__}.py`, `lifespan.py`, `workers/app.py`; delete `modules/usage/infrastructure/redis_counters.py`
- Test: `backend/tests/integration/jobs/test_rate_limits.py`

**Interfaces:**
- Produces: `DailyQuota(session_factory, *, window_seconds: int)` with today's `consume` and `refund` signatures and `QuotaState`; table `daily_quota(bucket, user_id, window_start, count)`, primary key on the first three.

- [ ] **Step 1: Keep every existing quota test**, run them against Postgres, and add: 50 concurrent requests at a limit of 20 admit exactly 20; a refund never goes below zero or into the next window; uploads work with Redis stopped.
- [ ] **Step 2: Implement** with one `INSERT … ON CONFLICT DO UPDATE … WHERE count < :limit RETURNING count`, in its own short transaction as today. The relay's hourly purge deletes windows older than 7 days. Counters start again once at deploy; say so in the release checklist.
- [ ] **Step 3: Remove `xfail`** from F16. Run and commit `refactor(usage): keep daily quotas in Postgres`

### Task 20: Idempotency keys

**Files:**
- Create: `backend/alembic/versions/0047_idempotency_keys.py`, `modules/jobs/idempotency.py`
- Modify: `modules/jobs/submission.py`, `modules/research/routers/{ask,conversations,research}.py`, `modules/extraction/routers/extractions.py`, `modules/evaluation/routers/evals.py`, `modules/documents/router.py`, `main.py` (CORS header), `frontend/lib/api.ts` and its callers
- Test: `backend/tests/integration/jobs/test_idempotency.py`

**Interfaces:**
- Produces: `idempotency_key(user_id, route, key, request_hash, status_code, body, created_at)`, primary key on the first three;

```python
@dataclass(frozen=True)
class Idempotency:                                   # IdempotencyDep, built from the header
    async def replay(self, s: AsyncSession, request: object) -> Replay | None   # 409 if the content differs
    async def record(self, s: AsyncSession, *, status_code: int, body: object) -> None  # same transaction as the work
```

- [ ] **Step 1: Write failing tests**: two simultaneous identical questions start one agent run and charge one quota unit; the same key with other content is 409; another user's same key is independent; after 24 h the key is free; a request that failed validation stores nothing; no header behaves as today; Retry and Batch create and start honour it.
- [ ] **Step 2: Implement.** `replay` inserts the key row first, so a simultaneous request waits on it and then reads the stored response. `submit_job` gains `idempotency: Idempotency | None`.
- [ ] **Step 3: Frontend:** one `crypto.randomUUID()` per user action, reused when that action is resent. Purge keys older than 24 h hourly.
- [ ] **Step 4: Run and commit** `feat(api): Idempotency-Key on requests that start work`

---

## Stage 8: Measure and finish

### Task 21: Separate lanes, the after report and documents

**Files:**
- Modify: `workers/app.py`, `services/dispatching.py`, `core/config.py`, `docker/compose.yml`, `docker/compose.prod.yml`, `docker/compose.laptop.yml`
- Create: `docs/adr/0031-report-steps-are-leased-and-dispatched-from-postgres.md`, `docs/operations/report-processing.md`, `docs/operations/failure-matrix/<date>-e2-after.{json,md}`
- Modify: `docs/architecture/{modular-monolith,pipeline-end-to-end}.md`, `docs/operations/release-checklist.md`, ADR-0010 (a link to 0031)

- [ ] **Step 1: Write failing tests**: with `FDI_SPLIT_LANES=true`, `ocr`, `semantic` and `fog_mapping` go to queue `fdi.azure` with their own limit of 2, and the rest to `fdi.steps`; with it off, everything uses one queue and one limit of 2.
- [ ] **Step 2: Implement** the setting and a compose service `azure-worker`.
- [ ] **Step 3: Measure** P1, F13a and F13b with lanes off and on, and all rows with the repair check off and on; 3 runs each, median. Compare lanes at the same total number of worker slots, so a gain is not just more workers.
- [ ] **Step 4: Apply the rule.** Show the user the numbers. Remove any pattern that did not help, with its setting and tests.
- [ ] **Step 5: Run everything:** `failure_matrix.py run --epic E2 --baseline <baseline>`. Expected: F1-F21 pass, no strict `xfail` left, throughput and p95 within 5% of the baseline. Also run S10's 13 scenarios and the full suites, and `scripts/score_pipeline.py` on stored results against `main`: no score drops.
- [ ] **Step 6: Move `run_stage`** to `backend/tests/support/run_stage.py`, update test imports, and drop it from documents' public names. Open a follow-up ticket to remove the `fdi.run_stage` message shim after one release.
- [ ] **Step 7: Write** ADR-0031, and an operations page covering stopped steps, service outages, rollback and all settings.
- [ ] **Step 8: Commit** `feat(processing): measured lanes and the E2 after report`
- [ ] **Step 9: Ask the user** whether to run one real Report on Azure, with the estimated cost. Do not run it otherwise.

---

## Spec coverage

| Spec | Tasks |
|---|---|
| §4.1-4.4 records, dispatch, claim, recovery | 3, 4, 5 |
| §4.5 lanes | 5, 16, 21 |
| §4.6 filing and facts | 6 |
| §5 failures, stopped steps, breakers | 7, 8, 13, 15 |
| §6 paid answers, OCR, search entries | 9, 10, 11, 12 |
| §7 Batches | 16, 17, 18 |
| §8 requests and quotas | 19, 20 |
| §9 screens | 13, 14, 15, 18 |
| §10 measuring | 1, 2, 21, and each task's rows |
| §11 rollout | 3 (old rows), 5 (shim, rollback), 21 |
| §12 rules | 21 checks scores; the rest as the spec's table |
