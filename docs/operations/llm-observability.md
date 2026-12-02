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

4. Start or restart the app with the overlay. The overlay joins `api`, `worker`, `agent-worker` and `outbox-relay` to the `fdi-obs-net` network:

   ```sh
   docker compose -f docker/compose.yml -f docker/compose.override.yml \
                  -f docker/compose.obs.yml up -d
   ```

5. Run the one-time setup. It is idempotent, so run it again after a price change:

   ```sh
   docker compose -f docker/compose.yml -f docker/compose.override.yml \
                  -f docker/compose.obs.yml exec api fdi-agent setup-langfuse
   ```

   It checks that Langfuse is reachable and accepts the keys, then:
   - makes Langfuse price the GPT deployment exactly as the usage ledger does (`FDI_LLM_INPUT/OUTPUT_COST_PER_MTOK_USD`);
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
- **Metadata:** `prompt.name`, `prompt.version` and `prompt.hash`. These are metadata, not a Langfuse prompt link: prompts are not managed in Langfuse until Phase 2.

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
docker compose -f docker/compose.yml -f docker/compose.obs.yml exec -T api fdi-agent purge-langfuse
```

## Upgrading Langfuse

The image is **pinned** (`4.91.0` in `observability/compose.yml`). Langfuse releases nearly every day. Before you raise the pin:
1. Read the release notes between the two versions.
2. Check the OpenTelemetry property mapping (`langfuse.com/integrations/native/opentelemetry`) against `backend/src/fdi/platform/obs/langfuse.py`. The unit test `backend/tests/unit/test_langfuse.py` locks the keys FDI sends.
3. Raise the tag, run `up -d`, and send one question as a canary.

## Backups

- **Locally:** none. Losing traces on a laptop is acceptable.
- **On a hosted `prod`:** back up the `fdi-obs_obs_*` volumes as you back up the application's.

## Troubleshooting

| Symptom | Check |
|---|---|
| No traces at all | `FDI_LANGFUSE_*` set in the container (`exec api env \| grep LANGFUSE`); the app was started with `-f docker/compose.obs.yml`; `fdi-agent setup-langfuse` succeeds |
| `langfuse.export_failed` in the worker logs | `docker compose -f observability/compose.yml ps`; `langfuse-web` logs |
| Traces arrive minutes late | The exporter sends `x-langfuse-ingestion-version: 4`; if the header is missing, ingestion can lag by up to 10 minutes |
| Generations have no cost | Run `fdi-agent setup-langfuse` (model price); the model name must match `gpt-4.1` with or without the build date |
| Can't open the UI from another machine | By design: it is bound to `127.0.0.1` |
