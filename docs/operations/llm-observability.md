# LLM observability (Langfuse)

FDI exports the spans that explain model behaviour to a self-hosted **Langfuse v4**. The spans cover the run, its graph nodes, the specialists, the model calls, the tool calls and retrieval, and the figure checks and answer policy. You can open one Research question and see:
- every prompt as the model saw it, and its reply;
- which Evidence each turn read;
- what each turn cost.

Decision: ADR-0024. Design: `docs/superpowers/specs/2026-12-02-llm-observability-design.md`.

Langfuse runs as its **own compose project, `fdi-obs`**, with its own Postgres, ClickHouse, Redis and MinIO. It shares nothing with the application stack. The application runs exactly the same whether it is up or not.

> Langfuse holds Invitee questions, model replies and Report text. Treat it like the application database. Its UI is for the admin only, bound to `127.0.0.1:9516`. Sentry never receives any of this content: a scrubber removes it.

## First start

1. Generate the secrets. This writes `observability/.env` (git-ignored) and prints the three app settings:

   ```sh
   python scripts/obs_init_env.py --admin-email you@example.com
   ```

2. Start the stack. The first start pulls about 2 GB of images and runs migrations for 1–2 minutes:

   ```sh
   docker compose -f observability/compose.yml up -d
   docker compose -f observability/compose.yml ps        # all healthy / running
   ```

3. Copy the printed `FDI_LANGFUSE_HOST`, `FDI_LANGFUSE_PUBLIC_KEY` and `FDI_LANGFUSE_SECRET_KEY` into the application's `.env` at the repo root.

4. Start or restart the app with the overlay. The overlay joins `api`, `worker`, `agent-worker` and `outbox-relay` to the `fdi-obs-net` network. Run from the repo root. `--env-file .env` is required: with `-f docker/compose.yml` the project directory is `docker/`, so the root `.env` is not found otherwise:

   ```sh
   docker compose -f docker/compose.yml -f docker/compose.obs.yml --env-file .env up -d
   ```

   If you keep a local, git-ignored `docker/compose.override.yml` (host-port remaps), add `-f docker/compose.override.yml` right after `docker/compose.yml`, here and in every command below. On a laptop add `-f docker/compose.laptop.yml` before `compose.obs.yml` (see [laptop-stack.md](laptop-stack.md)). The `fdi-obs` stack itself needs no `--env-file`: its project directory is `observability/`, where its `.env` lives.

5. Run the one-time setup. It is idempotent, so run it again after any model or price change goes live (see [Changing prompts and models](#changing-prompts-and-models)):

   ```sh
   docker compose -f docker/compose.yml -f docker/compose.obs.yml --env-file .env \
                  exec api fdi-agent setup-langfuse
   ```

   It checks that Langfuse is reachable and accepts the keys, then:
   - makes Langfuse price each model as the usage ledger does. It creates one model definition, `fdi-azure-gpt/<model>`, per distinct model among the live model configs in the registry, at that model's prices. When two live configs share a model at different prices, it uses the dearer input and output price, so Langfuse can then differ from the ledger, which prices each call at its own config. It deletes the definitions of models no longer live, and the single pre-registry `fdi-azure-gpt` one. If the registry cannot be read, it prices only the settings model (`FDI_GPT_MODEL` at `FDI_LLM_INPUT/OUTPUT_COST_PER_MTOK_USD`);
   - creates the run-quality score configs;
   - prints the trace-link template.

6. Open **http://localhost:9516** and sign in as the admin. The password is `LANGFUSE_ADMIN_PASSWORD` in `observability/.env`. Sign-up is disabled, so there is one org and one project (`fdi`).

## Stop and start

```sh
docker compose -f observability/compose.yml stop     # app keeps running; spans are dropped
docker compose -f observability/compose.yml start
```

If you stop `fdi-obs`, also start the app **without** `-f docker/compose.obs.yml`. Its external network no longer exists, so compose would refuse to start the app with the overlay. Or keep the app running: export failures cost nothing. They are counted, dropped and logged as `langfuse.export_failed` at most once a minute.

To turn export off entirely, unset `FDI_LANGFUSE_HOST`.

## What you see

One **trace** per Agent run delivery, named `agent.<graph>` (for example `agent.supervisor`).

| Field | Value |
|---|---|
| Session | The Conversation; else the Research session; else the run |
| User | The Invitee's id |
| Tags | `graph:<graph>`, `env:<FDI_ENV>` |
| Environment | `local` or `prod` (`FDI_ENV`) |
| Release | `FDI_RELEASE` |
| Trace metadata | `agent_run_id`, `company_id`, `correlation_id` |

The observation types are:

| FDI span | Observation | Name in Langfuse |
|---|---|---|
| `agent.run` | agent | `agent.run` (its input is the Invitee's request) |
| `agent.node` | chain | the node (`understand`, `plan`, `research`, …) |
| `agent.specialist` | agent | `<specialist>:<think\|act>` |
| `model.call` | **generation** | the operation (`understand`, `research.turn`, `synthesize`, …) |
| `agent.tool` | tool | the tool name |
| `service.retrieval`, `milvus.search` | retriever | |
| `verify.figures` | evaluator | |
| `answer.policy` | guardrail | |

What each generation records:
- **Model build:** the build Azure served, such as `gpt-4.1-2025-04-14`.
- **Parameters:** temperature, tool choice and tools offered.
- **Usage, cost and latency.**
- **Input:** the messages as the model saw them.
- **Output:** the reply, or the tool calls.
- **Metadata:** `prompt.name`, `prompt.version` and `prompt.hash`. Since Phase 2 these are the version in FDI's prompt registry (ADR-0025). They are metadata, not a Langfuse prompt link, because prompts are managed in FDI, never in Langfuse.

Level `ERROR` marks a failed call or span. Level `WARNING` marks any of these:
- a reply that should have been JSON but was prose (`llm.json_ok = false`);
- a truncated tool result;
- a call outside the pinned scope;
- an answer the policy replaced.

SQL, HTTP, MinIO and Celery spans are **not** sent to Langfuse; Sentry has them.

**LLM work outside the agent runtime** (O4) has its own traces, always sampled:

| Trace name | When | Session | Tags |
|---|---|---|---|
| `stage.semantic`, `stage.fog_mapping` | a model-calling pipeline stage runs for a Report (not on a cache hit) | the Report (`doc_id`) | `stage:<name>` |
| `extraction.run` | the worker runs a structured extraction run (under an agent's `run_extraction` tool it nests in the agent trace instead) | the extraction run | |
| `eval.judge` | `scripts/eval_answers.py --judge` judges one item; `report.json` records each item's `judge_trace_id` | the eval run | `eval` |

Their generations are `semantic.classify`, `fog.mapping`, `extract.field` and `eval.judge`. The eval script exports only when `FDI_LANGFUSE_*` is set in its own environment.

**From the ledger to the trace.** Every `llm_usage_event` row has a `trace_id`. Open `http://localhost:9516/project/fdi/traces/<trace_id>`.

## Saved dashboards (create by hand, once)

In Langfuse go to **Dashboards → New dashboard** and add widgets over observations:

1. **Operations.** Filter to type `generation`. Show:
   - count, p50 and p95 latency, and tokens, by `name` (the operation) and by `metadata.prompt.version`;
   - error rate (`level = ERROR`);
   - cost per day.
2. **Agent quality.** Show:
   - the run-quality scores over time (`verified_ratio`, `zero_tool_tasks`, `json_dropped`, `budget_truncated`, `policy_replaced`);
   - a trace table filtered by `zero_tool_tasks > 0`, `json_dropped > 0` or `budget_truncated = true`.

   Every finished Agent run gets these scores (O5). They are written to its trace after the run commits, and to
   `agent_run.result["quality"]` for SQL and the eval harness. They are deterministic; no model computes them:
   - `verified_ratio`: verified claims / all claims, unset when the run made none;
   - `claims_total`;
   - `policy_replaced`: the answer policy replaced the model's prose;
   - `zero_tool_tasks`: lookup tasks that finished without a tool call;
   - `json_dropped`: findings replies that were prose, not JSON;
   - `budget_truncated`: a task its tool or turn budget forced to finish. Such a run also ends `completed_partial`
     with `max_tool_calls`;
   - `stop_reason`;
   - `outcome_kind`;
   - `tool_failures`.
   A failed push is logged as `langfuse.scores_failed` and never affects the run.
3. **Prompt version comparison.** One operation, split by `metadata.prompt.version` or `metadata.prompt.hash`: tokens, latency, and the share of `WARNING` (JSON-parse failures).

## Retention: 180 days

The self-hosted edition has **no retention setting** (it is an Enterprise feature). FDI purges for itself, through the public API:

```sh
fdi-agent purge-langfuse --dry-run        # how many traces are older than FDI_LANGFUSE_RETENTION_DAYS
fdi-agent purge-langfuse                  # delete them
```

Run it daily, for example from cron beside the stack:

```sh
docker compose -f docker/compose.yml -f docker/compose.obs.yml --env-file .env exec -T api fdi-agent purge-langfuse
```

## Upgrading Langfuse

The image is **pinned** (`4.91.0` in `observability/compose.yml`). Langfuse releases nearly every day. Before you raise the pin:
1. Read the release notes between the two versions.
2. Check the OpenTelemetry property mapping (`langfuse.com/integrations/native/opentelemetry`) against `backend/src/fdi/observability/langfuse.py`. The unit test `backend/tests/unit/test_langfuse.py` locks the keys FDI sends.
3. Raise the tag, run `up -d`, and send one question as a canary.

The stores are pinned too: `postgres:17.12`, `redis:7.4.12` and Chainguard MinIO, each by digest. Chainguard publishes only `:latest` for free, so its digest is the only pin. To bump one, pull the new image, take its digest (`docker image inspect <image> --format '{{index .RepoDigests 0}}'`), and replace the pin.

## ClickHouse sizing

`observability/clickhouse/fdi-low-memory.xml` is mounted into `config.d/`. Langfuse's tables hold a few MiB. Without this file, ClickHouse's own diagnostics grew to 1.22 GiB resident and ~410 MiB on disk (measured 2026-12-05): `trace_log` had 9.6M rows, `text_log` 2.0M (a copy of the server log at the image's default `trace` level), and `asynchronous_metric_log` 72M.

What the file does:
- **Turns off the self-diagnostic log tables.** It keeps `query_log` and `error_log`, each expiring after 7 days, because they explain a slow or failing Langfuse query.
- **Lowers the server log level** to `warning`, with log files capped at 2 × 50 MB.
- **Shrinks the caches** (marks, primary index, query condition). Their defaults are GiB-sized, meant for dedicated servers.
- **Caps memory** at 75% of the container's `mem_limit` (1g).
- **Cuts background merge threads** from 16 to 4. The `merge_tree` thresholds in the file must stay within 4 × 2 = 8, or ClickHouse refuses to start its tables.

Result: about 160–260 MiB resident, with no idle CPU from log merges.

**Reclaim disk.** Turning off a log stops new writes, but the existing table stays on disk. Drop the old tables once, after the first start with the file:

```sh
docker exec fdi-obs-obs-clickhouse-1 sh -c 'clickhouse-client -u clickhouse --password "$CLICKHOUSE_PASSWORD" -q "SELECT name FROM system.tables WHERE database = \$\$system\$\$ AND name LIKE \$\$%_log%\$\$"'
# then, for each disabled log listed (trace_log, text_log, metric_log, ... and any query_log_N left after the TTL change):
docker exec fdi-obs-obs-clickhouse-1 sh -c 'clickhouse-client -u clickhouse --password "$CLICKHOUSE_PASSWORD" -q "DROP TABLE system.trace_log SYNC"'
```

Only `system.*` tables are dropped this way, never anything in `default`, which is Langfuse's data.

**Healthchecks** probe every 1–2 s while a store starts, then every 30 s (`start_interval`, Docker Engine 25+). Before this change they probed every 1–5 s for the stack's whole life.

## Backups

- **Locally:** none. Losing traces on a laptop is acceptable.
- **On a hosted `prod`:** back up the `fdi-obs_obs_*` volumes as you back up the application's.

## Troubleshooting

| Symptom | Check |
|---|---|
| No traces at all | `FDI_LANGFUSE_*` set in the container (`exec api env \| grep LANGFUSE`); the app was started with `-f docker/compose.obs.yml`; `fdi-agent setup-langfuse` succeeds |
| `langfuse.export_failed` in the worker logs | `docker compose -f observability/compose.yml ps`; `langfuse-web` logs |
| Traces arrive minutes late | The exporter sends `x-langfuse-ingestion-version: 4`; if the header is missing, ingestion can lag by up to 10 minutes |
| Generations have no cost | Run `fdi-agent setup-langfuse` (model prices). The generation's model must be a live model config's `model` (such as `gpt-4.1`, with or without the build date). Run it again after a model config goes live |
| Can't open the UI from another machine | By design: it is bound to `127.0.0.1` |

## Changing prompts and models

Prompt texts and the model each kind of call uses (each `Operation`) live in FDI's **prompt and model registry**, not in code or settings. A change is made as a **draft** on `local`, passes the **eval gate** (or the admin's review, for a review-only operation), is **approved**, and is then **promoted** to `prod`. Decision: [ADR-0025](../adr/0025-prompts-and-models-are-versioned-in-fdi-gated-by-eval-and-admin.md). Design: `docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md`.

The screen is **Prompts & models** (`/prompts`). Only an admin sees it (`fdi-admin grant-admin --email <you>`), and every route under `/api/v1/admin/llm-registry` returns 403 to anyone else.

Commands below use `dc`:
- **On local:** `docker compose -f docker/compose.yml --env-file .env`, plus `-f docker/compose.override.yml` if you keep a local port-remap file and `-f docker/compose.obs.yml` when `fdi-obs` is up.
- **On prod:** the `dc` defined in the [deploy-day runbook](deploy-day-runbook.md).

### Deploying the registry

1. **Migrations 0034–0038** run in `migrate` (`alembic upgrade head`):

   | Migration | Adds |
   |---|---|
   | 0034 | `llm_prompt_version` and `llm_model_config` (one live and one draft per name), and the ledger's `model_config_version` and `cost_usd` columns |
   | 0035 | `llm_eval_run` |
   | 0036 | the `registry` Audit path. Older `llm_registry.*` events stay under `research`, because the Audit log is append-only |
   | 0037 | the ledger source `registry_test` (the model test call) |
   | 0038 | `promotion_evidence` on both registry tables (the eval evidence of an imported version) |

2. **The seed** runs next in the same service: `alembic upgrade head && fdi-agent setup-checkpoints && fdi-agent seed-registry`.
   - It is idempotent, and it never changes what is live.
   - The first time, every in-code prompt becomes live at its own version and text (v0 included), and every operation gets a v1 model config from `FDI_GPT_DEPLOYMENT`, `FDI_GPT_MODEL` and `FDI_LLM_INPUT/OUTPUT_COST_PER_MTOK_USD` at temperature 0.
   - It prints `seeded N prompt(s), M model config(s); K code draft(s)`.
   - To run it by hand: `dc exec api fdi-agent seed-registry [--code-revision <sha>]`. The revision defaults to `FDI_RELEASE`.
3. **After the deploy,** run `dc exec api fdi-agent setup-langfuse` wherever `fdi-obs` is configured. It replaces the single `fdi-azure-gpt` model definition with one `fdi-azure-gpt/<model>` per live model. Run it again whenever an approval, rollback or import changes a live model or price.
4. **Evals need the benchmark on local.** `FDI_BENCHMARK_DIR` defaults to `docs/groundtruth/benchmark/v0`, and the image copies `docs/groundtruth`. The FOG eval also needs the TCS, RIL and REMC Reports processed on local.

### Local flow: draft → eval → approve → verify

**1. Draft.** Pick the operation on the screen.
- **Prompt.** Edit the prompt and compare it with live in the line diff. Text that is empty, only whitespace or over 100,000 characters is refused (422). A draft starts from live, or you can load any earlier version. Each name has one draft; saving again replaces it, and any eval it had goes stale. A code draft cannot be replaced from the screen: approve it as it is, or discard it first.
- **Model.** Set the deployment, model family, temperature (0–2) and prices.
  - Prices are pre-filled for the models the code knows (`gpt-4.1`, `gpt-4.1-mini`, `gpt-4.1-nano`, `gpt-4o`, `gpt-4o-mini`), as of the date shown. A model the table does not know must be priced.
  - Prices are kept to 4 decimals; more is refused (422).
  - Run the [test call](#the-model-test-call) before paying for an eval.

**2. Eval (where one covers the operation).** The map is `EVAL_FOR` in [`backend/src/fdi/modules/llmops/domain/gate.py`](../../backend/src/fdi/modules/llmops/domain/gate.py). The builder set these subsets, and the owner may widen them there:

| Operation | Eval | Items |
|---|---|---|
| `understand`, `plan`, `research.turn`, `verify.qualitative`, `synthesize` | S1 | every benchmark kind (96 items) |
| `extraction.turn` | S1 | `fact_lookup` and `calculation` |
| `analytics.turn` | S1 | `calculation` |
| `comparison.turn` | S1 | `cross_company` |
| `fog.mapping` | FOG | the TCS, RIL and REMC ground-truth statements |
| `semantic.classify`, `extract.field` (incl. `extract_unit`), `eval.judge`, `report.write`, `ask.turn` | none: **review only** | |

- **The estimate.** The eval panel shows the estimate and what is left of your daily spend cap before you start. The estimate is the mean cost of the last 20 comparable runs (completed supervisor runs for S1, `fog_mapping` stage runs for FOG) × items × 2 sides, plus the judge's calls when you tick it. With no history it shows 0, which means unknown, not free.
- **The cap.** The eval's spend counts against **your own** daily spend cap (`FDI_DAILY_COST_CAP_INR`, default INR 500).
  - The eval is refused when the estimate is more than what is left. If the cap runs out mid-eval, the eval fails.
  - An eval over every kind runs 96 items twice, so on local you may need to raise the cap for that day.
- **Other refusals.** The eval is also refused (409) while another eval is running, because evals run one at a time; for a review-only operation; and on prod.
- **How it runs.**
  - Live and the draft run on the same items in the same eval run.
  - S1 waits for each item at most 2 × `FDI_AGENT_WALL_CLOCK_SECONDS` + 5 min (35 min at the defaults). A pair not finished by then is cancelled, and the eval fails.
  - The whole eval has a 4-hour deadline. Eval runs are read-only: write tools answer "not available in an eval run".
- **When it fails without a verdict.** These cases give `failed` with no verdict:
  - the draft was never called ("the draft was never exercised by the eval's items");
  - the live side came from a stale cache or the code fallback ("live side degraded");
  - the spend cap ran out;
  - live moved during the eval;
  - the deadline passed.
- **The verdict** is strict no-drop. It fails if any per-kind `accuracy`, `citation_validity` or `completion_rate` drops, or any item live got right goes wrong. Each drop and each regressed item is listed. Regressed items link to their Langfuse traces; drops have no link. The LLM judge's scores are shown and never gate.

**3. Approve.** Add a note, then approve.
- **What approval refuses:**
  - "no eval of this draft";
  - "eval still running";
  - "the latest eval did not pass (…); there is no override";
  - "the eval evidence is stale: live or the draft changed since the eval; run a fresh eval";
  - a model config without prices or with a bad deployment name.
- **The re-pay warnings.** The screen says when the change makes future work pay again:
  - Any change to the `semantic.classify` or `fog.mapping` model config, even a price-only one, re-keys those stages' artifacts.
  - An `extract.field` **deployment** change. The extraction read cache is keyed by the deployment and the `extract_unit` prompt's hash, so a new deployment re-reads every Field read under the old deployment, the next time an Extraction run asks for it, and pays again. Fields never read before are not re-reads. Reads cached under a deployment you later roll back to match again. Changing only the model, temperature or price re-reads nothing.

  Existing Reports are never re-processed automatically.

**4. Verify.** New work picks the change up at once in the API and within about 30 s in the workers. Ask one question that uses the operation, then check two things:
- The Langfuse generation shows the new `prompt.version` and `prompt.hash`.
- The ledger shows the new `prompt_version` or `model_config_version`, with a `cost_usd`:

```sh
dc exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "
  select created_at, operation, prompt_name, prompt_version, prompt_hash,
         deployment, model_config_version, cost_usd
  from llm_usage_event order by created_at desc limit 10"'
```

Every step writes an Audit event on the `registry` path: `llm_registry.draft_saved`, `.eval_started`, `.eval_finished`, `.approved`, `.discarded`, `.rolled_back`, `.promoted`, `.test_call`, `.code_draft` and `.draft_discarded`.

### Promoting to prod

Prod takes no drafts, evals, approvals or discards. Each returns 409 with "drafting is done on local; promote with registry-export/import". Prod allows rollback, import and the test call.

```sh
# local: write every version approved here (never seed rows), with its eval evidence
dc exec api fdi-agent registry-export --out /tmp/registry-bundle.json
dc cp api:/tmp/registry-bundle.json ./registry-bundle.json
scp registry-bundle.json <vm>:/opt/fdi/

# prod
dc cp registry-bundle.json api:/tmp/registry-bundle.json
dc exec api fdi-agent registry-import /tmp/registry-bundle.json --as-email <admin email>
```

- **`--since <ISO time>`** (inclusive, UTC when it has no offset) exports only versions approved since then. Prefer a full export. Import skips what prod already has, and a `--since` bundle that leaves out a name's live version cannot move live (see the notes below).
- **`--as-email`** names the importing admin on the Audit events. It must be an admin account on prod. Without it, the events are written by `system` with no user.
- **What import does.** Each version keeps its name, number and hash.
  - A version prod already has with the same hash is **skipped**, so importing twice is a no-op.
  - A new version is inserted: live if it is the version **live on the source**, else retired.
  - Each import writes `llm_registry.promoted` with a summary of the evidence. The full evidence is on the row (`promotion_evidence`) and shows in the History panel.
- **What import refuses.** It prints `import refused: …`, exits 1, and writes **nothing**:
  - an unknown bundle format, or a malformed entry;
  - a version listed twice;
  - a prompt that is empty, over 100,000 characters, or whose hash does not match its text;
  - a model config that cannot go live;
  - a version prod has under the same number with a **different hash** ("the environments have drifted … resolve the drift by hand". It never renumbers);
  - a version prod has with the same hash but as a draft or a discarded draft;
  - `--as-email` naming a non-admin. One naming no account at all stops earlier, with `no account <email>` (exit 1, nothing written).
- **The output** lists `imported <kind> <name> vN`, `skipped … (already here)`, then `note:` lines, then the counts. A note means live on prod was **deliberately left unchanged**:
  - `<kind> <name>: no live version in the bundle; live here unchanged`. The bundle (usually a `--since` one) had no live entry for the name, so its versions went in retired. Export in full to move live.
  - `<label> is live on the source but retired here; live here unchanged -- roll back here to match`. Prod rolled back from that version earlier, and import never undoes a rollback. Roll back on prod if you want it live.
- **After importing a model config,** run the [test call](#the-model-test-call) on prod: local and prod may not have the same Azure deployments. Then run `fdi-agent setup-langfuse` if prod has `fdi-obs`.

### Rollback

A rollback makes a **retired** version live again, without an eval (it was live before). A model config is still checked for prices and a valid deployment. Rollback writes `llm_registry.rolled_back`, and workers pick it up within about 30 s.

- **On local:** in the History panel, choose **Roll back to vN**. Or call `POST /api/v1/admin/llm-registry/{prompt|model}/{name}/rollback` with `{"version": N}`.
- **On prod:** the same History panel works there, and needs no promotion. A later import never undoes it (see the notes above).
- **After rolling back on local,** roll back on prod as well. Exporting does not do it, because import never re-makes an existing version live.

### The model test call

**Test call** on the Model panel, or `POST /api/v1/admin/llm-registry/models/{op}/test-call`, sends one tiny request ("Reply with OK", with one no-op tool offered) to the deployment. It uses the operation's draft config, or live when there is no draft.
- **The result** is the model build Azure reports, or an error kind such as `http_404` for a deployment that does not exist. A deployment that cannot take tools refuses the request.
- **It costs money.** It writes a ledger row (source `registry_test`) under your user, and an Audit event.
- **It is allowed on prod.** Run it there after every model-config import.

### Code drafts and `fdi-agent health`

When a deploy changes a prompt's text in code, the seed on **local** makes it a **code draft** ("from code"), and live is unchanged. A screen draft of the same name is discarded and noted. Approve the code draft like any other, promptly when the deploy changed a tool the prompt describes.

```
$ dc exec api fdi-agent health
info llm_registry_code_drafts: research (from code 3718e31), synthesize (from code)
healthy
```

- **The line is informational.** It is marked `info` and does not change the exit code.
- **Workers** also log `llm_registry.pending_code_drafts` on their first pin.
- **Prod never creates code drafts.** Its seed logs `llm_registry.prod_code_drift` (prompt, code hash, live hash) instead, and `fdi-agent health` does not show it: check the `migrate` logs after a deploy. The fix is to approve the code draft on local and promote it.

### The settings-drift warning

`FDI_GPT_DEPLOYMENT` and `FDI_GPT_MODEL` no longer choose the model. They seed the config of an operation the registry does not have yet, and they serve a registry outage, together with the settings prices. Each process logs `llm_registry.settings_drift` once, on its first pin from the registry, listing the operations whose live deployment or model differs from the settings.

This is expected after you change a model through the registry, and it needs no action. If you want an outage to fall back to the same model, update the settings to match. To change the live model, use the registry, never `.env`.

### Known limitations

- **Approval is not instant in workers.** The API LISTENs and sees an approval at once. Workers poll, so they pin the old version for up to about 30 s, and an extraction plan preview (API) can briefly disagree with the worker that runs it. An API whose LISTEN connection dropped falls back to the same 30 s refresh.
- **Extraction runs do not store their pin.** A redelivered extraction run re-pins whatever is live then.
- **The extraction read cache is keyed by the deployment and the `extract_unit` prompt's hash.** A change of only the temperature, model name or price does not re-read Fields. A deployment change re-reads every Field read under the old deployment, the next time a run asks for it.
- **A new live `extract_unit` prompt re-keys every cached Field read,** through the prompt hash in the cache key, but the prompt screen shows no re-read warning for it. A change to the `extract_field` prompt does not re-key: its text is not in the key, so reads cached under the old text stay valid.
- **Stage caches re-key on any model-config change** for `semantic.classify` and `fog.mapping`, even a price-only one. Newly processed Reports then pay again.
- **Five operations are approved on review alone:** `semantic.classify`, `extract.field`, `eval.judge`, `report.write` and `ask.turn`.
- **Eval spend shares the admin's daily spend cap.** A separate eval cap on local is an open owner decision.
- **Evals cannot measure write tools,** because eval runs are read-only. The exercised-draft guard is eval-wide, not per item. The FOG eval checks the spend cap once, before it starts.
- **Reaping does not stop the worker.** An eval past its deadline is reaped (marked failed, "abandoned (deadline passed)") the next time an eval is started, but a worker still running it is not stopped: its child runs may keep spending until each finishes or times out. If that start is then refused, the reap and its Audit event roll back with it. The gate still reads the row as failed.
- **An eval holds worker slots for hours.** It holds one job-worker slot on the default queue, plus agent-worker slots for its child runs, for up to its 4-hour deadline.
- **Discarding a draft does not cancel its running eval.** The eval runs to the end and spends, though it can no longer approve anything.
- **A code draft stays after its code change is reverted.** Discard it on the screen.
- **Import edge cases.** Imported versions that were never live on prod still show as rollback targets there. A bundle edited by hand to mix entries with and without `status` is not supported.
- **The view `v_llm_operation_daily` has no cost column.** Per UTC day, operation, `prompt_version` and `model_version` (the served build), it counts calls, failures, tokens, latency and the retry rate. For cost, sum `llm_usage_event.cost_usd` (rows from before the registry have none) or use `fdi-agent costs`.
- **Prod code drift** is only in the logs (`llm_registry.prod_code_drift`), not in `fdi-agent health`.
- **Registry Audit events written before migration 0036** (on a database that ran an early registry build) are under the `research` path.
- **The test call** is not checked against the spend cap, though its cost counts toward it.
- **The screen:**
  - It learns that you are an admin from a 403 probe; the session has no `is_admin` flag.
  - Unsaved edits are guarded only by the operation links and a page unload. Browser or in-app back/forward and the shell's navigation links drop them without asking.
  - Approve can be disabled with no reason shown when the only cause is a just-started eval, or unsaved edits elsewhere on the page.
  - While a model form has unsaved edits, its re-key note compares against the live version it opened on, not a version rolled back to since.
  - The rollback buttons' visible text "Roll back to vN" is not contained in their accessible name, "Roll back <name> to vN". Voice-control users must say the full label.
  - Some details differ from the spec's sketch. The editor heading shows "Draft vN", not "Draft (from vM)". The deployment is a free-text field, not a dropdown. The eval summary is a table of metrics per kind.
  - A silent session refresh in one tab is not passed to other open tabs. This affects display only.
- **The API's URL scheme:** reads are plural (`/prompts/{name}`, `/models/{op}`), and actions take a singular `{kind}` (`/prompt/…`, `/model/…`).
- **Langfuse model definitions:**
  - If local and prod share one Langfuse project, `setup-langfuse` in one environment deletes the other's `fdi-azure-gpt/*` definitions. Give each environment its own project.
  - Two live configs of one model at different prices are priced in Langfuse at the dearer of the two, so Langfuse's cost can differ from the ledger's.
- **Not supported:** deployments in a second Azure resource, and mirroring prompts into Langfuse.

### Release check (to run)

This is the plan's Task 7.2, deferred because it needs Azure spend and the owner's approval. Record the results in the epic issue (#124).

1. **On local,** draft a one-word change to the `synthesize` prompt.
2. **Run its eval** (S1, every kind). Check the estimate against the remaining cap first, and raise `FDI_DAILY_COST_CAP_INR` for the day if needed. Expect `passed`, or a listed regression.
3. **Approve it** with a note. Check the `llm_registry.approved` Audit event.
4. **Ask one Research question.** Confirm the Langfuse generation `synthesize` shows the new `prompt.version`, and that the ledger row has that `prompt_version` and a `cost_usd`.
5. **Roll back** to the previous version. Check `llm_registry.rolled_back`, and that the next question uses the old version again.
6. **Promote.** Run `registry-export`, then `registry-import` into a second database standing in for prod (`FDI_ENV=prod`). Confirm that the version and hash match, that the `llm_registry.promoted` events carry the evidence, and that the import notes are as expected: the rolled-back version goes in retired, and live is unchanged.
7. **Test on the stand-in prod.** Confirm that drafting and evals return 409, while rollback and the test call work.
