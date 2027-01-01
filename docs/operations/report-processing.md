# Operating the processing of Reports

For whoever runs FDI: what to do when a Report does not move on, a service is away, a Batch stops or an alert comes. How it works is in [pipeline-end-to-end.md](../architecture/pipeline-end-to-end.md) (§2, §7), and why in [ADR-0031](../adr/0031-report-steps-are-leased-and-dispatched-from-postgres.md). Deploying and going back is in the [release checklist](release-checklist.md#steps-of-reports-sent-from-postgres-216). `dc` is the deployment's Compose command, as defined at the end of that page; SQL runs with

```sh
dc exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

**With [two lanes](#two-lanes)**, wherever a command here names `worker`, name `azure-worker` too, and use `dc --profile lanes`. The paid steps run there, and so are their log lines.

## In short

- A Report's work is rows in Postgres (`stage_run`). RabbitMQ only carries their ids; losing its messages loses no work.
- `outbox-relay` must run. It sends what is due, takes back the steps of lost workers and sends the alerts.
- A step that fails for now is tried again by itself. One that cannot succeed stops and says why. An open Processing run always ends as finished, finished with gaps, or stopped.
- Nothing that stopped is paid for again unless a person asks. An admin does that on the page **Processing**, tab Stopped steps.

## Stopped steps

Open **Processing**, tab Stopped steps (`/processing?tab=stopped`). It lists every step that stopped, with the technical error, and retries the chosen ones, or all of one kind, after showing the cost. Remove the cause first:

| Kind | Cause |
|---|---|
| `refused` | A key, a permission, or a PDF that Azure does not read |
| `unavailable`, `rate_limited` | A service was away, or too busy, for too long |
| `uncertain_charge` | See below |
| `missing_input` | A stored result has gone. Restore it, or ask for its stage: that costs money for `ocr`, and for what `semantic` and `fog_mapping` have no saved answer for. Another Batch does not repair it, as it keeps the stored result's record |
| `timed_out`, `resource`, `worker_lost` | The step took too long, ran out of memory, or killed its worker, several times |
| `code_error` | A bug |

Without the page, this lists what stopped in the latest run of each Report:

```sql
select r.doc_id, r.outcome, s.stage_name, s.error_kind, s.attempt, s.error
from processing_run r join stage_run s on s.processing_run_id = r.id
where r.outcome in ('stopped', 'with_gaps') and s.status = 'failed'
  and not exists (select 1 from processing_run n
                  where n.doc_id = r.doc_id and n.requested_at > r.requested_at)
  and not exists (select 1 from stage_run l
                  where l.processing_run_id = r.id and l.stage_name = s.stage_name
                    and l.created_at > s.created_at)
order by r.finished_at;
```

`POST /docs/<doc_id>/reprocess?from=<stage_name>`, as an admin, starts one again. What follows runs by itself, and what is stored is not paid for again.

**`ocr` stopped with `uncertain_charge`.** Azure was sent the PDF twice and gave no result; each may have been charged. Compare with the Azure portal:

```sql
select state, pages, submitted_at, updated_at, token is not null as has_token
from ocr_operation where doc_id = '<doc_id>' order by submitted_at;
```

Do not print `token`: it gives access to the result. Only a Retry by a person sends the PDF again, from the Report's page or the stopped steps; reprocessing does not. Each Retry may be charged twice. By hand it is `POST /api/v1/reports/<doc_id>/processing/retry` with `accepted_cost_inr`, the `retry_cost_inr` that `GET /api/v1/reports/<doc_id>/processing` shows.

**`semantic` stopped with `sections failed to classify`** (`code_error`). More than 5% of the sections, at least 2, got a reply that is no label. The replies are saved, so a restart reads the same ones and stops again, at no cost. Make another prompt version or model live for `semantic.classify`, then reprocess from `semantic`: every section is asked again and paid for.

## A Report does not move on

```sql
select stage_name, status, attempt, error_kind, error, available_at, dispatched_at,
       owed_since, heartbeat_at
from stage_run where doc_id = '<doc_id>' order by created_at;
```

| What it shows | What it means |
|---|---|
| `queued`, never sent | Other steps have all the places, a service it needs is away, its Batch is not running, or RabbitMQ is down (`step.publish_failed` in `dc logs outbox-relay`) |
| `queued`, `attempt` above 1 | The row before it failed; it is tried again at `available_at` |
| `queued` with an `error` | It could not be started, and `error` says why: MinIO is away, or for a step that asks a model `the prompt registry could not be read`. It uses no attempt and is sent again, at most 15 minutes apart |
| `queued`, `error_kind` `spending_limit` | See "Batches" |
| `running`, `heartbeat_at` older than `FDI_STEP_LEASE_SECONDS` | Its worker was lost. The relay queues it again, three attempts in all. For `semantic` and `fog_mapping` the count starts again when new answers were saved |
| Nothing open | The repair check settles the run within 5 minutes, if it has one. Otherwise reprocess |

`owed_since` is when a step was first due that could not be started then, or that an outage had queued again. Reprocessing from a step that waits for its `available_at` makes it due at once: use it after removing the cause. How far a paid step is: `select count(*), max(created_at) from paid_answer where doc_id = '<doc_id>'`.

## Azure, MinIO or Milvus is away

The steps that need it wait, use no attempt, and go on by themselves, as a rule within 10 minutes of its return. The tab Stopped steps shows it, and so does `select * from service_health where state <> 'closed'`: since when (`unavailable_since`), the last error, and when one step tries it next (`retry_at`). In `dc logs worker outbox-relay` (two lanes: `dc --profile lanes logs worker azure-worker outbox-relay`) there is one `service.breaker_opened`, `service.still_unavailable` for each try, and one `service.breaker_closed`.

- To try it now: `update service_health set retry_at = now() where state = 'open'`.
- A step that waited 24 hours stops as `unavailable`. Retry it once the service is back.
- It can take one wait longer when the step that tries it ends without having asked the service, and up to 5 minutes longer when that step's worker or message is lost.
- While `azure_ocr` is away each try sends a PDF, unless Azure has accepted that one already, and may be charged for. `select count(*) from ocr_usage_event where uncertain` counts the uncertain charges.
- To switch this off: `FDI_CIRCUIT_BREAKERS_ENABLED=false`, then `dc up -d api worker outbox-relay` (two lanes: `dc --profile lanes up -d api worker azure-worker outbox-relay`), [which restarts the workers](#more-steps-at-once). Every failure then uses an attempt.

## Batches and the spending limit

Only admins make, start, pause and resume Batches: on **Processing**, tab Batches, or through `/api/v1/batches`. Everyday uploads go first: all Batches together get one place fewer than the limit, at least one; with two lanes that holds in each lane, for its own limit. A Batch goes Report by Report.

```sql
select b.id, b.name, b.status, b.pause_reason, r.doc_id
from processing_batch b join processing_run r on r.batch_id = b.id
where r.finished_at is null order by b.created_at, r.requested_at;
```

- **`draft` or `paused`:** its steps stay `queued` until an admin starts or resumes it, on its page or with `POST /api/v1/batches/<id>/start` or `/resume`. Another request for one of its Reports gets 409 with the Batch's name. Only an `ocr` whose PDF Azure has accepted still runs: its result is paid for and is gone after a day.
- **An everyday request that joined a running Batch's Report** waits with it once the Batch is paused.
- **A Batch keeps a result whose prompt, model or version has changed**, without looking whether its file is still in MinIO. If it is gone, what reads it stops with `missing_input`. An everyday reprocess from the step whose file is gone repairs it, and pays; another Batch does not.

### It stopped at its limit

It is `paused` with the reason `spending_limit`. Nothing failed: free steps are finished, and each step that has to pay waits with its saved answers. To go on, use the Batch's page under Processing: "Raise the limit", then "Resume". Without the page:

1. `GET /api/v1/batches/<id>` shows `spent_inr`, `spending_limit_inr`, `estimated_ocr_inr` (the PDFs still to be read, with 500 pages for each that was never sent) and `more_needed_inr`, about what the **next** step in line lacks. That is also the amount the page proposes.
2. Raise the limit: `PATCH /api/v1/batches/<id>` with `{"spending_limit_inr": <more>}`. This alone starts nothing.
3. `POST /api/v1/batches/<id>/resume`. It answers 409 and names the amount while the limit is too low. A Batch a person had paused is resumed but stays at its limit, with only its free steps going on.

Which Reports wait, and what each PDF is expected to cost (empty for questions to a model, whose cost nobody knows):

```sql
select r.doc_id, s.stage_name, s.gaps->>'needs_inr' as needs_inr
from processing_run r join stage_run s on s.processing_run_id = r.id
where r.batch_id = '<id>' and r.finished_at is null and s.status = 'queued'
  and s.error_kind = 'spending_limit'
order by r.requested_at, r.id;
```

To leave it, do nothing: its finished Reports are not touched. To stop its free steps too, pause it.

**It stops again at once.** With more than 2 steps at a time, or while the language model is away, a later PDF can be looked at before the next step in line has paid, and it may need more than that one. Raise the limit by what the largest waiting PDF lacks: `more_needed_inr` (0 if null) plus `largest - next` from

```sql
select coalesce(max(needs), 0) as largest,
       coalesce((array_agg(needs order by requested_at, id))[1], 0) as next
from (select (s.gaps->>'needs_inr')::numeric as needs, r.requested_at, r.id
      from processing_run r join stage_run s on s.processing_run_id = r.id
      where r.batch_id = '<id>' and r.finished_at is null and s.status = 'queued'
        and s.error_kind = 'spending_limit') waiting;
```

If `more_needed_inr` is null and nothing is larger, just resume: it had stopped for the estimate of a PDF that has been read since.

**The limit bounds what FDI has recorded, not the Azure bill.** It can be passed by one model call for each of the Batch's steps that was running. An answer that was paid for and could not be recorded (`paid_call.not_saved` in `dc logs worker`, or with two lanes `dc --profile lanes logs azure-worker`), and a request that timed out, may be on the bill without being in the cost. Why a Batch stopped is in the Audit log (`batch.paused`).

## Alerts

`outbox-relay` checks every minute; `dc exec api fdi-agent health` shows the same and exits 1 while one holds. Each is sent once, and again only if something is added or it had cleared.

| Alert | Holds while | What to do |
|---|---|---|
| `stopped_steps` | A step stopped in the last 24 hours and was not retried | See "Stopped steps": remove the cause, retry. It clears then, or after the 24 hours |
| `service_unavailable` | A service is away for over 5 minutes | See above. It clears by itself |
| `processing_backlog` | Something has not moved for an hour. A long queue alone does not alert | The text names the cause, next table |

| Cause in the text | Where to look |
|---|---|
| "cannot be started" | `select doc_id, stage_name, owed_since, error from stage_run where status = 'queued' and error is not null and available_at > now()`. `AccessDenied` is MinIO refusing the key |
| "lost their worker" | The sweep does not work: the log of `outbox-relay` |
| "are due and none starts" | A place is free and no worker takes a step: `dc ps`, the worker's log, RabbitMQ, `step.publish_failed` in the log of `outbox-relay`. Also when there are fewer worker processes than places (raise `FDI_WORKER_CONCURRENCY` or lower the limit), and with two lanes when `azure-worker` is not running |

`relay.stuck` in the relay's log: its connection to Postgres had gone silent for 10 minutes, and it started itself again. Nothing to do unless it repeats; then look at the network between the containers.

## More steps at once

Set `FDI_STEP_LIMIT_TOTAL`, with as many worker processes (`FDI_WORKER_CONCURRENCY`), then `dc up -d api worker outbox-relay`: all three send steps and must agree. With unequal values the lower one decides and messages are sent for nothing.

With two lanes `FDI_STEP_LIMIT_TOTAL` is not used. Raise the limit of the lane that is short of places, with its worker's processes: `FDI_STEP_LIMIT_AZURE` with `FDI_AZURE_WORKER_CONCURRENCY`, or `FDI_STEP_LIMIT_STEPS` with `FDI_WORKER_CONCURRENCY`. A Batch's share follows each lane's own limit: with 2 and 2, one paid step and one other.

**Restarting a worker interrupts what it runs.** Queued steps are not affected. A running one is killed after 10 seconds, begins again once its lease has run out (2 minutes) and has then used one of its three `worker_lost` attempts. What was saved is not paid for again, but the call it was in may be paid twice, a whole OCR too if the PDF was just being sent. So pause running Batches, and wait until no paid step runs:

```sql
select doc_id, stage_name, started_at from stage_run
where status = 'running' and stage_name in ('ocr', 'semantic', 'fog_mapping');
```

### Two lanes

Off by default. With `FDI_SPLIT_LANES=true` the steps that wait for Azure (`ocr`, `semantic`, `fog_mapping`) have a queue (`fdi.azure`), a worker (`azure-worker`) and a limit of their own, and the others theirs (`fdi.steps`, read by `worker`). A long Azure step then never keeps the quick ones waiting. Whether it is worth a second worker: [measured](#measured).

**On.** Wait until no paid step runs ([why, and the query](#more-steps-at-once)). In `.env`: `FDI_SPLIT_LANES=true`. Start the worker of the profile `lanes` with everything that sends steps: `dc --profile lanes up -d api worker azure-worker outbox-relay`. Keep the profile from then on, or the next `dc up` leaves `azure-worker` as it was: `COMPOSE_PROFILES=lanes` in `.env` is enough if the command names no profile, but Compose ignores it beside `--profile graph`, as in production, so add `--profile lanes` to `dc` there. Then check that somebody reads each queue:

```sh
dc exec rabbitmq rabbitmqctl list_queues name consumers
```

`celery`, `fdi.steps` and `fdi.azure` must each have at least one consumer. With none on `fdi.azure`, no Report gets past `ocr`.

**Off.** Wait in the same way. `FDI_SPLIT_LANES=false`, `dc --profile lanes stop azure-worker`, `dc up -d api worker outbox-relay`, and take the profile away. `worker` reads all the queues then, so nothing stays behind; the same check shows it.

Either way may be done with steps queued: none is lost or done twice, as they belong to Postgres. Only running ones are the reason to wait. Switch the lanes off before going back to a release without them.

### Connections to Postgres

Postgres allows 100 (`max_connections`). Every engine has a pool of up to 15, so full pools would need far more than that, with and without lanes:

| Process | Number | Pool | Others | With full pools | Expected, from the code |
|---|---|---|---|---|---|
| `api` | 1 | 15, and 15 for the quotas | 2 LISTEN, and 1 for each request that is sending steps | 33 or more | 33 |
| `worker` | 2 | 15 | lease, sending | 34 | 8 |
| `azure-worker` (lanes) | 2 | 15 | lease, sending | 34 | 8 |
| `agent-worker` | 2 | 15 | lease, checkpoints | 34 | 20 |
| `outbox-relay` | 1 | 15 | watchdog | 16 | 4 |
| a command (`fdi-...`) | 1 | 15 | sending | 16 | 3 |
| **Total** | | | | **167 or more** (133 without lanes) | **76** (68) |

A worker process does one step or job at a time and uses few sessions for it, so its pool stays nearly empty. The last column is an estimate, not a measurement, and no maximum: every upload, retry or start of a Batch that sends steps opens one connection more while it does.

Three of the 100 are reserved for superusers. That helps nobody here: with `.env.example` the application's own user is the superuser, so it can use those too, and then `psql` is refused like everything else.

Watch this, above all before and after adding an API process or raising one of the `..._CONCURRENCY` settings:

```sql
select client_addr, state, count(*) from pg_stat_activity
where datname = current_database() group by 1, 2 order by 3 desc;
```

Act when the sum stays above 80, or a log says `too many clients already`: lower the concurrency again, or raise `max_connections`. Raising it needs more memory for Postgres, which has 1 GB in production (`docker/compose.prod.yml`), and a restart of it.

## Settings

All optional. `.env.example` explains each. After a change: `dc up -d api worker outbox-relay`, with two lanes `dc --profile lanes up -d api worker azure-worker outbox-relay`. [That restarts the workers](#more-steps-at-once).

| Setting | Default |
|---|---|
| `FDI_STEP_LIMIT_TOTAL` | 2 |
| `FDI_SPLIT_LANES`; `FDI_STEP_LIMIT_AZURE`, `FDI_STEP_LIMIT_STEPS` | false; 2, 2 (used in place of the total) |
| `FDI_WORKER_CONCURRENCY`, `FDI_AZURE_WORKER_CONCURRENCY` (Compose only) | 2, 2 |
| `FDI_STEP_LEASE_SECONDS`, `FDI_STEP_RESEND_AFTER_SECONDS` | 120, 300 |
| `FDI_STEP_TIME_LIMIT_OCR_SECONDS`, `_SEMANTIC_`, `_DEFAULT_` | 1800, 14400, 3600 |
| `FDI_AZURE_DI_POLLING_TIMEOUT_S` (below the time limit of OCR) | 600 |
| `FDI_STEP_ATTEMPTS_RATE_LIMITED`, `_UNAVAILABLE`, `_WORKER_LOST`, `_RESOURCE` | 5, 5, 3, 3 |
| `FDI_STEP_ATTEMPTS_TIMED_OUT`, `_UNCERTAIN_CHARGE`, `_CODE_ERROR` | 2, 2, 2 |
| `FDI_STEP_ATTEMPTS_TOTAL` (all kinds together) | 8 |
| `FDI_STEP_RETRY_FIRST_WAIT_SECONDS`, `_LONGEST_` | 30, 900 |
| `FDI_CIRCUIT_BREAKERS_ENABLED`, `FDI_CIRCUIT_BREAKER_FAILURES` | true, 3 |
| `FDI_CIRCUIT_BREAKER_LONG_WAIT_SECONDS`, `_FIRST_COOLDOWN_`, `_LONGEST_COOLDOWN_`, `_LONGEST_OUTAGE_` | 60, 30, 600, 86400 |
| `FDI_REPAIR_CHECK_ENABLED`, `FDI_REPAIR_CHECK_INTERVAL_SECONDS` | true, 300 |
| `FDI_OUTBOX_RELAY_INTERVAL_SECONDS`, `FDI_RELAY_STUCK_AFTER_SECONDS` | 2, 600 |
| `FDI_ALERT_STOPPED_STEPS_HOURS`, `FDI_ALERT_SERVICE_UNAVAILABLE_SECONDS`, `FDI_ALERT_PROCESSING_WAIT_SECONDS` | 24, 300, 3600 |
| `FDI_RATE_LIMIT_RETRIES_PER_DAY` | 20 |
| `FDI_DISPLAY_TIME_ZONE` | Asia/Kolkata |

`FDI_EXTRACTION_SCHEMA_PATH` is not optional. Without it, and without an edited taxonomy in MinIO, `fog_mapping` stops as `unavailable` with `the taxonomy document could not be read`, after five attempts at no cost. Set it, `dc up -d api worker`, and retry the step. If the same sentence comes with `refused` and `AccessDenied`, MinIO does not let FDI read `schema/field-extraction-schema.json`.

## What is not covered

- **The Azure bill.** See the limit above.
- **Files of a deleted Report after a crash.** They are deleted after the Report's rows, so an API that is killed in between leaves them, without a log line. To find them: `select subject_id as doc_id, details->>'checksum' as checksum, occurred_at from audit_event where action = 'report.deleted' order by occurred_at desc`, then look in MinIO for `artifacts/<doc_id>/`, `extractions/<doc_id>/` and `documents/<checksum>.pdf`, and in Milvus for entries with `doc_id == "<doc_id>"`. What failed without a crash is logged (`dc logs api worker | grep may_be_left`). Delete by hand, but `documents/<checksum>.pdf` only if `select id from document where checksum = '<checksum>'` finds nothing: the PDF may have been uploaded again. `checksum` is empty for Reports deleted before #223.
- **Postgres being away.** Processing waits. There is no standby copy, and backups are the deployment's task.
- **Whether figures are right.** A finished Report has all its parts; that says nothing about their values.
- **Agent runs and API jobs** have their own recovery (ADR-0008, ADR-0010).

## Measured

On GitHub's machines with 4 CPUs and a fake Azure, so the speeds compare versions and settings and do not predict production. Each number is the median of 3 runs. [All of it](failure-matrix/2027-01-02-e2-after.md), and [before this design](failure-matrix/2027-01-01-e2-baseline.md).

| Question | Result |
|---|---|
| Failure scenarios that pass | 36 of 36, in every run. Before: 8 of 32. The slowest to recover takes 5 minutes: RabbitMQ has lost its messages (F5b) |
| Ten Reports at once, before and after | 10.0 and 15.7 Reports a minute (+63%). 95% are done within 60 s and 38 s (-39%). The target was: not more than 5% slower |
| Two lanes, 4 places both times | Ten at once: 23.8 without and 22.0 with (-7%), 95% within 25.1 s and 27.1 s (+8%): worse. 20 at once: no clear difference. An upload during a Batch: 8.6 s and 7.7 s (-8%): better. **Decision open**; they are off |
| The repair check | No clear difference in speed, and every scenario passes without it too. **Decision open**; it is on |
| Half an hour's outage with 10 Reports | With the circuit breakers none needed a Retry, and no step more than 2 attempts. Without them all 10 did, after 5 attempts. So the breakers stay |

To measure again: `scripts/measure_processing.py`, on GitHub as the workflow "Measure processing" (no Azure, no cost). It compares the runs in pairs, as both sides of a run have the same machine, and says better or worse only if all three agree and the median change is more than 5%. Three runs are weak evidence: three that differ only by chance agree in direction one time in four.

### The deploy, rehearsed

On 2027-01-01 the [release checklist](release-checklist.md#deploy-it-in-this-order) was carried out on GitHub, with images built from the release before this one (`ea1b6e96`) and from this one, on **made-up data**: a handful of small Reports, and a fake Azure. All of it passed:

- **Deploy with nothing waiting**: no Processing run began in the 6 minutes after the start, which is longer than the repair check's interval. No PDF was sent, and the finished steps (108) and figures (76) were the same as before. The log held none of the errors of step 12. The two optional backfills filed 2 of 2 Reports and left the number of figures as it was. A new upload was complete after 32 s.
- **Roll back** with a Batch and a Report at work: `close-open-steps` listed the unfinished Report, the old release started on schema `0040`, finished that Report from the printed steps and read a new one.
- **Forward again**, with a step cut off and its old message still waiting: the message took that Report up from its step, and it was completed. No other Report got a Processing run.

`migrate` took 7 s, with the start of its container. That says little about a large database, and nothing was learned about the owner's own data.
