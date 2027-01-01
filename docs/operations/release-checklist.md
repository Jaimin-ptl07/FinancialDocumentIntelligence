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
6. **Before migration 0041** (Processing runs): stop all workers before running migration 0041. It marks every `running` step as failed with kind `interrupted`; a step a live worker finishes afterwards would be `done` and still carry that kind.
7. **After deploy**: `dc exec api fdi-agent health` exits 0, and a Sentry trace of one `/ask` shows the run's spans under the request.

## Steps of Reports sent from Postgres (#216)

From this release a Report's work is rows in `stage_run` (`queued`), not messages in RabbitMQ. It needs `outbox-relay` running: without it, lost steps are not recovered. Nothing is reprocessed by the deploy itself.

**Deploy.**

1. Let running Reports finish if you can: a step that is stopped starts again from its beginning, at its own cost.
2. Stop everything that processes Reports, old workers above all. One that stays up takes `fdi.run_step` messages it does not know and throws them away; the step is then sent again five minutes later.
   `dc stop api worker agent-worker outbox-relay`
3. `dc pull && dc up -d` (locally `dc up -d --build`). `migrate` runs first. Messages of the old release that are still in RabbitMQ become requests.
4. Check: upload one Report. `dc logs --since 5m outbox-relay worker` shows no repeated `outbox.relay_tick_failed`, `step.dispatch_failed` or `step.publish_failed`, and
   ```sh
   dc exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
     "select status, count(*), min(created_at) from stage_run where processing_run_id is not null group by 1"'
   ```
   shows at most `FDI_STEP_LIMIT_TOTAL` (2) `running`.
5. A step that was running at step 2 was marked `interrupted` if this deploy ran migration 0041; if an earlier deploy ran it, the step still says `running`. Its message normally goes back to RabbitMQ when the old worker stops, and then becomes a request. Check that none was left behind:
   ```sql
   select old.doc_id, old.stage_name from stage_run old
   where old.processing_run_id is null
     and (old.status = 'running' or old.error_kind = 'interrupted')
     and not exists (select 1 from processing_run r where r.doc_id = old.doc_id);
   ```
   For each row, once the workers are idle: `POST /docs/<doc_id>/reprocess?from=<stage_name>`.

**Filing and facts are steps too (#217).** Deploy as above: everything stopped first, as an old worker does not know the steps `company_link` and `facts`. A Report that is being processed across the deploy gets both by itself. The release before did that work just after a step had ended, so a Report whose last step ended as its worker was stopped can have been left out. Make up for it once, after the deploy; it costs nothing: `dc exec worker fdi-companies backfill`, and when its steps are done `dc exec worker fdi-facts backfill`. Old Reports are not reprocessed, and do not count as incomplete for want of the two steps.

**Failures are retried by kind (#218).** There are more attempts at a step than before, and each starts from its beginning: `semantic` (#220) and `fog_mapping` (#221) keep the answers they have got, and `ocr` (#222) collects what Azure has accepted.

No migration. A Report that already stopped is not started again by the deploy: find and restart those as the [runbook](deploy-day-runbook.md) says. `FDI_STEP_ATTEMPTS_TOTAL` (8) limits the attempts of all kinds together; `FDI_STEP_ATTEMPTS_*` those of each kind. Rolling back to #216 or #217 needs nothing more than below: they wait for `available_at` too.

**Steps wait while a service is away (#219).** Migration 0043 adds the table `service_health` and the empty column `stage_run.owed_since`; both are quick, and no step is changed. Nothing to set: the breakers are on. While Azure is away one step tries it every 30 seconds to 10 minutes, from its beginning, but with the answers it has saved. After the deploy `select * from service_health` is empty or all `closed`; otherwise see the [runbook](deploy-day-runbook.md). To turn them off without a rollback: `FDI_CIRCUIT_BREAKERS_ENABLED=false` for `api`, `worker` and `outbox-relay`. A rollback to a release from before this one needs `dc run --rm --no-deps api alembic downgrade 0042` with the NEW image, after step 1 below; steps that were waiting are then sent at once, and use attempts.

**Model answers are saved as they arrive (#220).** Migration 0044 adds the table `paid_answer`. Reports from before have no saved answers, so their `semantic` is not made again by itself if its stored result goes. A section that failed for now no longer becomes `OTHER` at once: the step is tried again. To roll back to a release without 0044, do the steps below and, before the older release starts, `dc run --rm --no-deps api alembic downgrade <its last migration>` with the new image. That drops the saved answers, so a `semantic` or `fog_mapping` that had not finished is paid for again from its beginning.

**Failed line mappings are tried again, or named (#221).** It needs #218 (attempts), #219 (migration 0043) and #220 (migration 0044, saved answers) in the same release or before it. All of them go live together with #224 (see below). No migration of its own, and no stored result is made again: without failures `fog_mapping` has the same result under the same key. Where a call failed for now the step is tried again; where Azure refused it, the run ends `with_gaps` and names the group of lines. A Report from before with such failures is not touched. If it is reprocessed from `fog_mapping` or before it, its run now ends `with_gaps` too, at no cost. An evaluation of a mapping prompt now fails when three calls in a row fail for now, instead of scoring what was not mapped. After a roll back, a Report whose gaps a Retry had filled keeps its figures until it is reprocessed: the older release then finds the earlier result, with the gaps.

**What is sent to OCR is recorded (#222). It goes live together with #224:** only a Retry by a person sends a Report that stopped with `uncertain_charge` to OCR again. Migration 0045 adds the table `ocr_operation` and the column `ocr_usage_event.uncertain`. A PDF that Azure was reading when the old worker was stopped is not known to the new one and is sent, and paid for, again: let running `ocr` steps finish first. The cost of OCR now counts in `processing_run.cost_inr`; earlier runs are not corrected. The image needs the new package `pypdf`, so build it again. `FDI_AZURE_DI_POLLING_TIMEOUT_S` was ignored until now: it is how long one attempt waits for a result, so check that `.env` has no small value (600 is the default, and must stay below `FDI_STEP_TIME_LIMIT_OCR_SECONDS`). To roll back to a release without 0045, downgrade as for #220, also once no `ocr` step is running: the tokens are dropped, and a PDF that was still being read is paid for again.

**Deleting a Report keeps what was spent on it (#223).** Migration 0046 lets `ocr_usage_event.doc_id` and `.stage_run_id` be empty. It is quick and changes no row; charges of Reports deleted earlier are gone and do not come back. Nothing is cleaned by the deploy: PDFs of Reports deleted earlier stay in MinIO (`documents/`), and a Report whose chunks changed at some time can still have old entries in search until its `index` runs again. To clean those, `dc exec api fdi-retrieval reindex` once: it writes every Report's entries again, from stored vectors, and can only reach Azure for a Report with an input that is out of date. A collection that is no longer in use (an earlier `FDI_MILVUS_COLLECTION`) is not cleaned when a Report is deleted: drop it. To roll back to a release without 0046, downgrade as for #220: this deletes the OCR charges of Reports deleted since, and the admins' totals shrink by them. Stop the old `api` before the new one starts, as the steps above do: the old one does not take the lock that keeps an upload from losing its PDF to a deletion.

**A person sees what happened, and can retry it (#224).** No migration. #218 to #224 go live in one release. In this order: let running `ocr` steps finish; build the image again (`pypdf`, #222); migrate to 0046 (0043 #219, 0044 #220, 0045 #222, 0046 #223); start `api`, `worker`, `agent-worker` and `outbox-relay` from the same image; then the frontend. Optional settings: `FDI_RATE_LIMIT_RETRIES_PER_DAY` (20) and `FDI_DISPLAY_TIME_ZONE` (Asia/Kolkata). Afterwards open a Report that had stopped: `GET /api/v1/reports/<id>/processing` says so and offers a Retry with its cost. Nothing is retried by the deploy. `GET /documents/<id>/stages` shows the technical text to admins only from now on. Rolling back #224 alone needs nothing, but then nobody can retry an `uncertain_charge`: a Retry that is open goes on. The frontend of the same release shows all this (#225): without it nobody is asked about the cost, so a Retry that costs money can only be sent by hand. It needs #224, so roll the frontend back with or before the API.

**An admin can process Reports in a Batch (#227).** Migration 0047 adds the table `processing_batch` and the columns `processing_run.batch_id` and `.batch_doc_id`. It is quick and changes no row; nothing is processed by the deploy. A Batch's `spending_limit_inr` is stored and shown, and **does not stop it yet** (#228). Only admins see and use `/api/v1/batches`. All of `api`, `worker` and `outbox-relay` must run this release before the first Batch is made: an older one would start, and pay for, the steps of a Batch that has not started or is paused. For the same reason a rollback to a release without 0047 must go through `close-open-steps` below, which ends every Batch. Then downgrade as for #220 (it refuses while a Batch has unfinished Reports): this drops the Batches with their names and limits, and the Processing runs stay, with what they cost.

**Admins see every stopped step, and are alerted (#226).** No migration. It adds the page Processing for admins and three alerts, and goes live with #224 or after it: `api`, `outbox-relay` and the frontend from the same release. Optional settings: `FDI_ALERT_STOPPED_STEPS_HOURS` (24), `FDI_ALERT_SERVICE_UNAVAILABLE_SECONDS` (300) and `FDI_ALERT_PROCESSING_WAIT_SECONDS` (3600). Afterwards open Processing: what stopped before the release and never succeeded is listed, and nothing of it is retried by the deploy. `fdi-agent health` exits 1 while one of the new alerts holds. Rolling back needs nothing.

**Roll back.** The old release does not know queued steps, or not `company_link` and `facts`. It would leave them, and their Reports would stay "being processed" for ever, so end them first, with the NEW image:

1. `dc stop api worker agent-worker outbox-relay`
2. `dc run --rm --no-deps api fdi-agent close-open-steps > unfinished-reports.txt`. It prints a line `<doc_id> <stage>` for each stage an unfinished Report has to start again from: its topmost steps that had not finished. Reports that reprocessing is wrong for are not in the file for that step; the command names them on the terminal. They are the ones with an unfinished `fdi-companies backfill`, and the ones that only had still to be filed or to have their figures stored. Note whether it named any. Last it names the Reports that waited in a Batch which had not started or was paused. They are not in the file, as nobody has asked for that money to be spent: leave them, or ask the Batch's owner. **Reports of a Batch that was running are in the file**: started again from it, they are paid for as everyday work, without the Batch's limit. To avoid that, pause the Batches first. It marks every Batch as finished, so make a new one later, once this release is back, for what is left.
3. Only if the older release comes before migration 0041: `dc run --rm --no-deps api alembic downgrade 0040`. This drops the Processing runs, and the daily quota counters with them. The old `migrate` does not start on a schema it does not know.
4. Check out the previous SHA, set its `IMAGE_TAG`, `dc pull && dc up -d`. Its workers log `Received unregistered task` for each `fdi.run_step` message left in RabbitMQ and drop it: expected.
5. If step 2 named Reports for the backfills, or a `company_link` or `facts` step had failed in a run that was already closed: `dc exec worker fdi-companies backfill`, and when its steps are done `dc exec worker fdi-facts backfill`. Both are free. In the older release the first runs the `issuer` stage by itself and nothing after it. Do not reprocess those Reports from `issuer`: the older release would go on to `fog_mapping`, which is paid for.
6. For each line in the file: `POST /docs/<doc_id>/reprocess?from=<stage>`. Do not start from `ocr` instead. A stored result is reused only if the older release would make it from the same inputs with the same stage version, prompt, model and taxonomy; otherwise it is made again, and `ocr`, `semantic` and `fog_mapping` are paid for. The listed stages and everything after them run again under the same rule: a paid one among them is paid for, unless its stored result still fits.

## One-time notes

- **`FDI_EXTRACTION_SCHEMA_PATH` must be set in `.env`.** `docker/compose.yml` passes it on without a default, so without it the containers get an empty path. Unless an edited schema is stored in MinIO, processing then finishes without making any figures. Check before a deploy: `dc config | grep FDI_EXTRACTION_SCHEMA_PATH` must show a path.
- **Daily quotas move from Redis to Postgres (#230).** Counters start again once at this deploy, so an Invitee who had used up a daily limit gets a full one. The old `fdi:quota:*` keys in Redis expire by themselves. `FDI_RATE_LIMIT_REDIS_URL` is no longer a setting: a line left in `.env` is ignored and can be deleted at leisure.

`dc` above is shorthand for the deployment's Compose command, run from the repo root. Locally that is `docker compose -f docker/compose.yml --env-file .env` (add `-f docker/compose.override.yml` if you keep a local port-remap file); on the production host it is the `dc` the deploy-day runbook defines (`sudo docker compose -f docker/compose.prod.yml --env-file .env --profile graph`, run from `/opt/fdi`). For example, locally in bash:

```sh
dc() { docker compose -f docker/compose.yml --env-file .env "$@"; }
```
