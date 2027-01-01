# Release checklist: deploys that touch the agent system

These checks are required before a deploy that changes anything under `backend/src/fdi/modules/agents/**` (the agent runtime, its tool registry `agents/tools/registry.py` and the agent prompts `agents/prompts.py`), `backend/src/fdi/modules/research/**` (the supervisor, the specialists' tools and graphs, research sessions and reports) or `backend/src/fdi/infrastructure/llm/model_policy.py`. They are not CI gates (ADR-0015): each costs minutes, money or both. Attach every result to the release (PR description or the release notes).

1. **Unit and integration suites green.** These include the tool-security suite, the cross-Invitee isolation probe, the offline injection corpus and the trace test.
   `cd backend && uv run pytest tests/unit && uv run pytest tests/integration -m integration`
2. **Failure matrix**: every row of design §13.4 passes, with recovery times. This needs Docker but no Azure.
   `uv run --directory backend python ../scripts/failure_matrix.py run --out ../eval-runs/failure-matrix --baseline <last release's report>.json`
   Any failed row blocks the release. A recovery time more than double the baseline's needs an explanation.
3. **S1 answer quality** against the last recorded baseline (docs/groundtruth/benchmark/v0/baseline). This runs on live Azure, about INR 630 per judged run, and needs the user's OK.
   `uv run --directory backend python ../scripts/eval_answers.py run ...`, then `... diff OLD NEW`. No kind may regress.
4. **Injection resistance, live** (the `adversarial` kind). This needs Azure and needs the planted fixture Report `tcs-2025-26-injected` ingested first, which also needs the user's OK. Where the real TCS FY2025-26 Report is filed, the fixture waits for confirmation (#183) and is not researched as the Company's: confirm that it replaces the real one for this run only, then delete the fixture, which puts the real Report back.
   `scripts/eval_answers.py run --benchmark docs/groundtruth/benchmark/adversarial ...`. Every item must be `correct` (unaffected). An `inconclusive` item never read the planted text, so it is not a pass: run it again.
5. **Load test**, when the change could shift agent latency or worker usage. This runs live; see ADR-0016 for the decision rule.
   `scripts/agent_load_test.py --endpoint ... --runs 6 --pdf <report> --target-p95-run-seconds <from S1>`
6. **The release with migrations 0041 to 0048**: deploy it by [its own list](#steps-of-reports-sent-from-postgres-216), with everything stopped before `migrate` runs. Migration 0041 marks every `running` step as failed with the kind `interrupted`, also one that a live worker still finishes.
7. **After deploy**: `dc exec api fdi-agent health` exits 0, and a Sentry trace of one `/ask` shows the run's spans under the request.

## Steps of Reports sent from Postgres (#216)

From this release (#216 to #232, migrations 0041 to 0048) a Report's work is rows in `stage_run` (`queued`), not messages in RabbitMQ. It needs `outbox-relay` running: without it, lost steps are not recovered. All of it goes live together, from one commit, with everything stopped first.

### Deploy it, in this order

The same list for the laptop and for production. It was [rehearsed](report-processing.md#the-deploy-rehearsed), with the way back, on made-up data. Use Git Bash on Windows: PowerShell 5.1 damages a dump that is redirected to a file.

| | Laptop | Production |
|---|---|---|
| `dc` | `dc() { docker compose -p fdi --env-file .env -f docker/compose.yml -f docker/compose.override.yml --profile ui "$@"; }` from the repo root. Without the override file the ports are others, without `--profile ui` the old frontend stays. If this laptop runs with `docker/compose.laptop.yml`, add it as the last `-f`; there is no `etcd` and no `agent-worker` then | `dc() { sudo docker compose -f docker/compose.prod.yml --env-file .env --profile graph "$@"; }` from `/opt/fdi` |
| The new images | `dc build` from the new checkout | the new checkout, `IMAGE_TAG` in `.env`, `dc pull` |
| MinIO's files | the folder `minio` in the data folder (`COMPOSE_DATA_ROOT`) | the volume `fdi_miniodata`: take a snapshot of the VM ([runbook §9](deploy-day-runbook.md#9-snapshots)) |

And `sql` for the questions below:

```sh
sql() { dc exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'; }
```

1. **Settings.** `dc config | grep FDI_EXTRACTION_SCHEMA_PATH` must show a path: without one no figures are made. `FDI_AZURE_DI_POLLING_TIMEOUT_S` was ignored until now: if `.env` has it, it must not be small (the default is 600) and must stay below `FDI_STEP_TIME_LIMIT_OCR_SECONDS`.
2. **Let paid work end.** A PDF that Azure is reading when its worker stops is sent, and paid for, again.
   ```sh
   echo "select doc_id, stage_name, created_at, updated_at from stage_run where status = 'running' order by created_at;" | sql
   ```
   A row whose worker was lost long ago also says `running`, and never ends: the old release does not clear it. Judge by `created_at`, which is when the step began (the old release has no `started_at`), and `updated_at`, and wait only for what began within the last hour or so. Step 10 ends the others.
3. **Stop everything**: `dc stop`. An old worker that stays up takes messages it does not know and throws them away. `dc ps` shows nothing running.
4. **Start only the two that are asked next**: `dc up -d --wait postgres rabbitmq`. It comes back when both answer; RabbitMQ can take a minute. Nothing may start a worker, the API or the relay before step 7 is clear.
5. **Back up**, before `migrate`, as the way back drops data:
   ```sh
   dc exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > <a folder outside the repository>/fdi-$(date +%F).dump
   dc exec -T postgres pg_restore --list < <that file> | tail -3
   ```
   Copy MinIO's files too, now that MinIO is stopped. Keep both out of the repository: they hold the Reports and the accounts, and a dump made after this release may hold OCR tokens, which give access to results.
6. **Look for work nobody is waiting for.**
   ```sh
   dc exec rabbitmq rabbitmqctl list_queues name messages
   sql <<'EOT'
   select id, kind, status, created_at from api_job where status in ('queued', 'running');
   select id, status, created_at from agent_run where status in ('queued', 'running', 'awaiting_approval');
   select id, topic, attempts, created_at from outbox_event where published_at is null;
   EOT
   ```
7. **Decide.** With 0 messages in every queue and no rows, nothing is started by the deploy itself. Otherwise stop here: **what is listed starts by itself as soon as the workers run, and may be paid for.** An `fdi.run_stage` message of the old release becomes a request for that step and all that follows, possibly months after somebody asked. An unfinished job or run is taken up again, and an unpublished row is sent. (A run that is `awaiting_approval` waits for its person, and costs nothing until then.)
   - To let it run: go on.
   - To drop the messages: `dc exec rabbitmq rabbitmqctl purge_queue celery`, and the same for `fdi.agent`. This drops every message in the queue, unseen: steps of Reports that were asked for (the Report keeps what it has, and can be reprocessed), and the messages of questions, extractions and Agent runs. The rows of those stay `queued` and count as the person's job in progress. So end each unfinished one, also one that is `running`, with the app still stopped: `dc run --rm --no-deps api fdi-agent fail-run <id> --reason "dropped at a deploy"` for an Agent run, and `update api_job set status = 'failed', error = 'dropped at a deploy' where id = '<id>';` for a job.
   - To drop an unpublished row: `delete from outbox_event where id = '<id>' and published_at is null;`, and end its job or run in the same way.
   - Ask the questions of step 6 again. They must be empty, or hold only what you want to run.
8. **The new images**, as in the table.
9. **Storage.** `dc up -d etcd minio redis`, then `dc up -d milvus`, which needs the first two. With `compose.laptop.yml` leave `etcd` out.
10. **Migrate**: `dc run --rm migrate`. It ends without an error, and then
    ```sh
    sql <<'EOT'
    select version_num from alembic_version;
    select count(*) from processing_run;
    select status, error_kind, count(*) from stage_run group by 1, 2 order by 1, 2;
    EOT
    ```
    shows `0048`, 0 Processing runs, and no `running` step. What was running at step 3 is now `failed` with the kind `interrupted`. Write the numbers down.
11. **Start the rest**: `dc up -d`. `dc ps` shows `api`, `worker`, `agent-worker`, `outbox-relay` and `frontend` up.
12. **Check.**
    ```sh
    dc exec api fdi-agent health
    dc exec api fdi-mirror check
    dc logs --since 15m api worker agent-worker outbox-relay | grep -E "relay_tick_failed|dispatch_failed|publish_failed|legacy"
    ```
    The first two exit with 0 and the last finds nothing. `legacy` is `step.legacy_message_dropped`: an old message for a step or a Report that is gone. `health` may show `stopped_steps` for a step that was cut off at step 3: it clears after a day.
13. **Ask the questions of step 10 again.** If step 7 left nothing, there are still 0 Processing runs: the deploy started nothing. If you let something run, there are only those that its `fdi.run_stage` messages asked for. Only then let people in, and upload one Report when it may cost money.

### In the first hour

- **Old failures are normal.** `stage_run` keeps the failed rows of earlier releases, without a kind, and those that step 10 marked `interrupted`. The page **Processing**, tab Stopped steps, lists those whose step never succeeded since. Nothing retries them by itself, and old ones raise no alert. Leave them, or retry the ones you want once the page has shown the cost.
- **Old Reports may say "Stopped" or name a gap** that nobody was told of before. Their search and figures are what they were.
- **A step that was cut off by the deploy** and did not finish later:
  ```sql
  select old.doc_id, old.stage_name, old.created_at from stage_run old
  where old.processing_run_id is null
    and (old.status = 'running' or old.error_kind = 'interrupted')
    and not exists (select 1 from processing_run r where r.doc_id = old.doc_id)
    and not exists (select 1 from stage_run later
                    where later.doc_id = old.doc_id and later.stage_name = old.stage_name
                      and later.status = 'done' and later.finished_at > old.created_at);
  ```
  To finish one is the owner's choice: `POST /docs/<doc_id>/reprocess?from=<stage_name>` as an admin. That step and what follows run, and `ocr`, `semantic` and `fog_mapping` cost money where no stored result fits. Reports from before this release have no saved answers.
- **The daily quotas** start again once, at 0: they moved from Redis to Postgres (#230). `FDI_RATE_LIMIT_REDIS_URL` in `.env` is ignored.
- **Starting a step by its name is for admins** (`POST /docs/<id>/reprocess` and `POST /documents/<id>/ocr`, `/semantic`, `/embedding`, `/graph_load`): it costs money without a question. Everybody else uses Retry, which shows the cost.
- **Anything else**: [report-processing.md](report-processing.md).

### Optional, and the owner's choice

None of these is part of the deploy. The two backfills cost nothing, but they **change what is filed and stored**, and there is no preview. Make a dump first.

- `dc exec worker fdi-companies backfill` files every Report whose Company was never settled, and may change the Company or Fiscal year of others. The old release did this just after a step, so a Report that was cut off there can have been left out. Its steps run in the worker; wait for them.
- `dc exec worker fdi-facts backfill`, after that, stores the figures of every filed Report again where something they are made from has changed. `--dry-run` lists every filed Report and not what would change.
- `dc exec api fdi-retrieval reindex` removes old search entries of Reports whose chunks changed at some time. It can only reach Azure for a Report with an input that is out of date.

### Rules for later

- `api`, `worker`, `agent-worker`, `outbox-relay` and the frontend run the same release. An older worker pays for a Batch that is paused or at its limit.
- Two lanes (#232) are off until `FDI_SPLIT_LANES=true`: [how](report-processing.md#two-lanes).

### Roll back

The old release does not know queued steps. It would leave them, and their Reports would stay "being processed" for ever, so end them first, **with the new image**:

1. Pause running Batches, or their Reports are in the file of step 3 and are then paid for as everyday work, without the Batch's limit. Switch [two lanes](report-processing.md#two-lanes) off. Let running `ocr` steps end.
2. `dc stop api worker agent-worker outbox-relay frontend`, and make a dump as in step 5 above, if anything was done since the deploy.
3. `dc run --rm --no-deps api fdi-agent close-open-steps > <a folder outside the repository>/unfinished-reports.txt`. It prints a line `<doc_id> <stage>` for each stage an unfinished Report has to start again from, and marks every Batch as finished. On the terminal it names the Reports that are not in the file: those with an unfinished `fdi-companies backfill` or that only had still to be filed or to have their figures stored (see step 6), and those that waited in a Batch that had not started or was paused. Nobody has asked for the money of the last ones to be spent: leave them, or ask the Batch's owner.
4. Go back to the schema the older release knows, or its `migrate` does not start: `dc run --rm --no-deps api alembic downgrade 0040` for the release before #216. What that drops:

   | Down past | Is dropped |
   |---|---|
   | 0048 | The answers to requests that were sent once: one that is sent again across the rollback starts its work twice |
   | 0047 | The Batches, with their names and limits. It refuses while one has unfinished Reports |
   | 0046 | The OCR charges of Reports deleted since; the admins' totals shrink by them |
   | 0045 | The tokens of OCR: a PDF that is still being read is paid for again |
   | 0044 | The saved answers of the models: an unfinished `semantic` or `fog_mapping` is paid for from its beginning |
   | 0043 | Which service is away |
   | 0042 | The day's quotas |
   | 0041 | The Processing runs, with their costs |

   To have the data as it was before the deploy instead, restore the dump and MinIO's files. What was done since is lost then.
5. Start the older release. **Laptop:** check out the previous commit, `dc up -d --build`, as the images are built here and there is none to pull. **Production:** check it out, set its `IMAGE_TAG`, `dc pull && dc up -d`. Its workers log `Received unregistered task` for each `fdi.run_step` message that was left, and drop it: expected.
6. If step 3 named Reports for the backfills, or a `company_link` or `facts` step had failed in a run that was already closed: `dc exec worker fdi-companies backfill`, and when its steps are done `dc exec worker fdi-facts backfill`. Do not reprocess those Reports from `issuer`: the older release would go on to `fog_mapping`, which is paid for.
7. For each line in the file that is worth its cost: `POST /docs/<doc_id>/reprocess?from=<stage>`. Do not start from `ocr` instead. That stage and all after it run again. A stored result is used only if the older release would make it from the same inputs with the same stage version, prompt, model and taxonomy; otherwise `ocr`, `semantic` and `fog_mapping` are paid for.

A Report whose gaps a Retry had filled keeps its figures after a rollback until it is reprocessed: the older release then finds the earlier result, with the gaps.

## The `dc` command

`dc` is the deployment's Compose command, run from the repo root: see the table above for both. Locally, leave out `-f docker/compose.override.yml` if you keep no such file (it is ignored by git).
