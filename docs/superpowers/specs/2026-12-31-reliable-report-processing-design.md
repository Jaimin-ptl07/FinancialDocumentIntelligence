# E2: Reliable report processing

**Status:** approved 2026-12-31. Issue #15, roadmap epic E2. Nothing here is built.
**Terms:** `CONTEXT.md`. New ones: Processing run, Batch, Finished with gaps.

## 1. Why, and what it delivers

FDI must load dozens of Reports without anyone watching. Today a failed step is never retried, a lost step can stay "running" forever, and a crash throws away model answers already paid for.

After E2, every Report either finishes or says why it did not, and an admin can load a Batch with a spending limit.

**E2 makes processing finish or explain itself. E3 makes the numbers trustworthy.**

### In scope
- Report processing: from upload until the Report is searchable and its facts are stored.
- Retries, recovery, repeat-safe paid calls, circuit breakers, limits, Batches, clearer status, the failure suite and its measurements.
- Two supporting changes to the whole app: daily quotas move from Redis to Postgres, and requests that start work accept an idempotency key.

### Not in scope
| Item | Where |
|---|---|
| Which companies to load, bulk loading itself, whether a figure is right or acceptable | E3 |
| Better structure or section detection | E4 |
| Agent run recovery, budgets and circuit breakers for research chat | E5 (S10's recovery stays as is) |
| Fetching filings automatically | E14 |
| Faster steps, such as parallel model calls inside `semantic` | Later, if the baseline justifies it |
| Standby copies of Postgres, RabbitMQ or MinIO; backups | Deployment work. While Postgres is down, processing waits |

### This would be a failure even if it works
- A second pipeline beside the current one.
- Paying twice for an answer FDI already has.
- A Report shown as finished when something is missing.
- Old Reports being reprocessed, and paid for, because of the rollout.

## 2. What happens today

Traced in code and checked with read-only queries on 2026-12-30/31. Paths are under `backend/src/fdi/`.

| Finding | Where |
|---|---|
| Upload stores the Report, then publishes `ocr` straight to RabbitMQ. If that fails it is only logged, and the Report never starts | `modules/companies/routers/companies.py:410` |
| Next steps are published after a step finishes, outside its transaction. A crash or broker outage in between loses them | `workers/tasks.py:222` |
| No automatic retry for a failed step | `workers/tasks.py:210` |
| A redelivered message creates a new record, so the old one stays "running" | `modules/documents/pipeline/run.py:131` |
| If Postgres is down when a step fails, recording the failure fails too | `run.py:236` |
| `semantic` keeps nothing until its last call. It has made up to 1,122 calls in one step | `modules/documents/stages/semantic.py` |
| `fog_mapping` saves its result as done even when model calls failed, so they are never repeated | `modules/facts/stages/fog_mapping.py:173` |
| OCR waits without a time limit; the timeout setting is stored but unused | `infrastructure/ocr/azure.py:39` |
| Filing under a Company and storing facts only log their failures | `workers/tasks.py:129-187` |
| "Ready" means `index` is done, even if other steps failed | `modules/companies/services/reports.py:198` |

**The 15 failed and 3 running records.** All 18 were followed by a later success, so no Report is stuck now.

| Count | Cause | Covered by |
|---|---|---|
| 6 failed | `chunks`: the stored `semantic` result was missing | Rebuild the missing input (§5.1) |
| 3 failed | `fog_reason`: a code bug, fixed 2026-08-08 | Stops with a reason |
| 3 failed | Missing graph or vector store configuration, since fixed | Stops with a reason |
| 3 failed | Out of memory, Milvus error, dropped OCR connection | Automatic retry |
| 3 running | The worker was lost; probably its message too, when RabbitMQ was recreated (fixed in #173). Not provable | Lease and sweep (§4.4) |

## 3. Approaches

| | How lost work is noticed | Trade-off |
|---|---|---|
| **A. Track steps in Postgres** | Leases and the existing relay | Needs a migration and changes to the step runner. Covers every fault found, using ADR-0010's pattern |
| B. RabbitMQ and Celery retries | The broker | Less code, but the failed list sits apart from status and cost, next steps can still be lost, and pausing needs Postgres anyway |
| C. Periodic repair check only | Comparing records with the step order | Smallest change, but cannot tell slow from dead, and has no retry timing, attempt limits or Batch control |

**Picked (2026-12-31): A, plus C's repair check as a safety net.** A separate workflow engine was ruled out as a parallel pipeline.

The user added these requirements with the pick: every type of failure handled, distributed work with state and statistics in Postgres, a stateless application, idempotent jobs and requests, retries with backoff, checkpoints, and circuit breakers.

### Reliability checklist

| Concept | Today | In this design |
|---|---|---|
| State in Postgres | Mostly. Daily quotas live only in Redis; an unstarted step lives only in RabbitMQ | Both move to Postgres. RabbitMQ carries only step ids; Redis holds nothing that matters |
| Stateless application | Yes for API, workers and relay. In-process caches (settings, embedding model, 30-second prompt registry) can be rebuilt; no local files | Kept, and tested with two of each running (F17) |
| Distributed work | Any worker can take any step | Kept. Limits are counted in Postgres, across all workers |
| Idempotent jobs | Leases for agent runs and API jobs; not for steps | Leases for steps (§4.3) |
| Idempotent requests | Same PDF uploads once. A double-clicked question or extraction starts and pays twice | `Idempotency-Key` (§8) |
| Retries and backoff | Inside a model call only | Per step, by failure type (§5) |
| Checkpoints | Between steps only | Also after every paid call (§6) |
| Circuit breakers | None | One per outside service, shared by all workers (§5.3) |
| Timeouts | Model calls only | Every step, OCR included (§4.4) |
| Separate capacity (bulkheads) | Agents and processing are separate | Azure and local steps separated too, if measured better (§4.5) |
| Backpressure | None | The backlog waits in Postgres; RabbitMQ gets only what can run (§4.2) |
| Dead letters | None | Stopped steps stay visible with a reason and can be retried (§5.2) |
| Fencing of late workers | An open database transaction | A lease token checked before every write (§4.3) |

**Exactly-once is not promised for Azure.** If a connection drops after a request is sent, FDI cannot know whether Azure charged for it. §6 limits this instead.

## 4. How steps run

The step order, stages, stored results and `run_stage`'s hashing stay. What changes is how a step is requested, claimed, finished and recovered.

### 4.1 Records

**`processing_run`** (new): one request to process a Report.
- Holds the Report, optional Batch, who asked, the starting step, when it was requested and finished, the outcome and its gaps.
- Outcome: `complete`, `with_gaps`, `stopped` or `cancelled` (the Report was deleted). Empty while open.
- Its cost total is kept on the row and updated with each charge. The row outlives its Report, with the file name and no link (a Batch's run keeps the Report's id as plain text in `batch_doc_id`, so that a Report with several runs still counts once; added with #227), so deleting a Report never lowers a Batch's recorded spending.
- A Report has at most one open Processing run, enforced by a unique index.
- Asking again while one is open adds the requested step to it. It never starts a second run.
- If that step is already queued, nothing more is needed. If it is **running**, its row is marked `rerun_requested`, and finishing it queues it once more. Otherwise a Company corrected while `facts` was running would leave figures under the old one.
- If the open run belongs to a Batch that is a draft or paused, the request is refused with the Batch's name, so it never waits silently.

**`stage_run`** (extended): one row per attempt at a step.
- New columns: `processing_run_id`, `attempt`, `available_at`, `dispatched_at`, `started_at`, `lease_token`, `heartbeat_at`, `error_kind`, `gaps`, `rerun_requested`.
- The existing but unused `queued` status now means "owed". `input_hash` becomes nullable, because it is known only at the claim.
- At most one `queued` or `running` row per Report and step, enforced by a unique index over rows that belong to a Processing run. Rows written by the earlier version have none, so they never collide with it.
- Freshness checks use `started_at`, falling back to `created_at` for old rows. Without this, queue time would count as start time and `DagResolver.unsettled` would misjudge what a step read.

**The queued row is itself the outbox entry.** It is written in the same transaction as the work that makes it due, and published after commit. This keeps ADR-0010's rule but needs no second row in `outbox_event`, so priority, pause and limits are decided with one query.

### 4.2 Requesting and publishing

1. **Upload** writes the document, its Processing run and a queued `ocr` row in one transaction. A stored Report can no longer be left unstarted.
2. **Finishing a step** marks it done and queues the steps that are now ready, in one transaction under the existing document lock. Ready means: in this Processing run's plan, out of date, all inputs current, and not already queued or running. A step with several inputs is therefore queued once, by whichever input finishes last.
3. **The dispatcher** publishes due rows and stamps `dispatched_at`. It runs straight after a commit, and on every relay tick as the fallback. The message carries only the `stage_run` id.
4. It takes ordinary uploads first, then Batches, oldest first. It skips rows whose Batch is paused or whose service has an open breaker.
   - *Clarified in #227:* Batches go **Report by Report**: their rows are ordered by when each Report's Processing run was requested. By due time alone every `ocr` would go before any second step, and a pause or the spending limit would leave many Reports that are paid for and none that is usable. A Report that waits for its next attempt or for a service does not hold up the next one, and a row that was published and never claimed goes behind all others for one more such wait.
5. It never publishes beyond a lane's limit (§4.5). A short lock per lane keeps two dispatchers from both filling the last slot.
6. A row published but not claimed within 5 minutes is published again. This covers a RabbitMQ that lost its queue.

All existing ways to start a step use this same request function: reprocess, the single-step routes, the mirror and retrieval commands, and the Company backfill, which today runs a step directly (`modules/companies/services/resolution.py`). `POST /documents` still only stores a file, as today.

### 4.3 Claiming and finishing

- A worker claims a row by changing `queued` to `running` and writing its lease token. Any other delivery of the same id finds nothing to claim and exits.
- The heartbeat renews every quarter of the lease (120 s by default) **from its own thread**. `semantic`, `fog_mapping` and `embedding` block the event loop, so the timer agent runs use would never fire.
- A worker that has not renewed for two thirds of the lease starts no more paid calls.
- Storing a result, saving an answer and finishing all check the token first. A worker that lost its lease writes nothing more to Postgres.
- The lease replaces the advisory lock now held on an open transaction for the whole step.

### 4.4 Recovering lost work

The relay's sweep, every few ticks:
- A `running` row with a stale heartbeat becomes `failed`, with kind `worker_lost`, or `timed_out` if it passed its time limit. The next attempt is queued in the same transaction.
- Each step has a hard time limit that kills its process: OCR 30 minutes, `semantic` 4 hours, all others 1 hour. The longest recorded are 8 minutes, 1.9 hours and 22 minutes.

**Repair check**, every 5 minutes, open Processing runs only: if nothing is queued or running, work out what is ready and queue it, or close the run. It never looks at a Report without an open run, so a new step version cannot start paid work on old Reports.

### 4.5 Lanes and limits

- `azure` lane: `ocr`, `semantic`, `fog_mapping`. `local` lane: everything else.
- Each lane has a limit on steps in progress across **all** workers (default 2 each). It also caps parallel use of Azure.
- Batches may use at most the limit minus one, and never less than one, so an ordinary upload does not wait behind a two-hour Batch step.
- The first version uses one shared lane with today's limit of 2. Splitting it, with its own queue and worker service, is kept only if the measurement improves.

### 4.6 Filing and facts become steps

Filing under a Company, and storing facts, become two steps in the same order: `company_link` (after `issuer`) and `facts` (after `fog_reason` and `company_link`). They get the same retries, recovery and status.
- They write to Postgres and always run; a stored result never skips them.
- Correcting a Report's Company or Fiscal year requests `facts`, replacing today's separate task.
- A Report Awaiting confirmation is not a failure. `facts` finishes with that reason, and confirming requests it again. The run ends `with_gaps`: "Figures waiting for you to confirm the Company".

## 5. Failures

### 5.1 Types and retry rules

| Kind | Examples | Rule |
|---|---|---|
| `rate_limited` | Azure 429 | Up to 5 attempts, never sooner than Azure asks |
| `unavailable` | Timeout, dropped connection, 5xx, Milvus or MinIO down | Up to 5 attempts with backoff |
| `worker_lost` | Killed, out of memory, power loss | Up to 3 without progress, then stop |
| `timed_out` | Passed the step's time limit | Up to 2 |
| `resource` | Out of memory, reported by the step | Up to 3 |
| `missing_input` | A stored result has gone | Rebuild the step that made it, once per Processing run, **only if that is free**: a local step, or one whose answers are all saved. Otherwise stop and show the cost |
| `refused` | Unreadable PDF, wrong key, content filter | Never retried automatically |
| `uncertain_charge` | OCR sent, no reply | One automatic repeat per Report (§6.2) |
| `code_error` | Anything unrecognised | Up to 2 |

- **Backoff:** 30 s, 2 min, 8 min, then 15 min, with random jitter. The wait is a time in Postgres, so no worker sits idle and a restart loses nothing.
- These retries sit above the existing 4 quick attempts inside each model call.
- **Progress resets `worker_lost`:** if new paid answers were saved since the last attempt, the count starts again. Repeated deployments cannot stop a long `semantic` step, while a step that keeps killing its worker still stops.
- Postgres unreachable at the finish: keep trying while the lease lasts, then give up. The sweep queues it again and the stored result is reused.

### 5.2 Stopped steps

When attempts run out, the step stays `failed`, with its kind and a plain-language reason. Steps that need it wait; unrelated steps continue. This is the holding area: an admin list of stopped steps, filtered by kind, with the technical error and Retry for one or all of a kind.

**Retry** continues from what is saved. It resets the attempt count, repeats only what failed and is recorded in the Audit log. If OCR must be paid for again, the button shows the estimated cost first.

- Retry opens a new Processing run linked to the earlier one, whose record does not change.
- **From the Batch screen** (admin), the new run joins the Batch, spends from its limit and obeys its pause. A finished Batch returns to running.
- **From a Report's page**, it is an ordinary run. An Invitee can never spend a Batch's money.

### 5.3 Circuit breakers

One Postgres row per service: Azure OCR, Azure OpenAI, MinIO and Milvus.
- **Opens** after 3 `rate_limited` or `unavailable` step failures in a row for that service across all workers, or at once when Azure asks for a wait longer than 60 s. Any success resets the count.
- Three is below the limit of 5 attempts on purpose: one Report processed alone must trip the breaker before it runs out.
- **While open**, steps needing that service stay queued **without using an attempt**. Other steps continue.
- **After 30 s** (doubling to 10 minutes) one step is let through as a test. Success closes the breaker; failure opens it again. The test does not use an attempt either.
- After 24 hours waiting on one service, a step stops with that reason.

Breakers affect report processing only. Research chat neither trips nor obeys them.

## 6. Never paying twice

### 6.1 Model answers

- `semantic` and `fog_mapping` make each model call through one helper. It looks for a saved answer first, using the Report, step and a hash of the prompt version, model settings and exact request.
- The answer and its cost are saved together in one transaction, as soon as it arrives.
- A retry, replay or rebuild reuses every saved answer. A new prompt or model version does not match, so it is asked again (ADR-0025 unchanged).
- Before each call the helper checks the lease, whether the Batch is paused, and its spending limit.
- **Limit of the guarantee:** a crash can repeat at most the one call in progress for each running step.
- Answers are deleted with their Report.

**Failed calls are no longer saved as final.**
- Temporary failures use the normal step retries.
- Calls refused by Azure, or still failing after that **while the service is otherwise working**, are listed as gaps and the step finishes.
- An outage never becomes a gap: while the breaker is open the step waits, and after 24 hours it stops.
- `semantic` keeps its rule: more than 5% failed sections means the step fails.
- A Retry that fills gaps stores its result under a new key, so later steps see the change.

### 6.2 OCR

OCR is one large charge, so its operation is recorded in `ocr_operation`:

| State | Saved | After a crash |
|---|---|---|
| `submitting` | Before sending | The charge is uncertain: repeat once per Report, count both charges, then stop for a person |
| `accepted` | As soon as Azure replies, with its operation token | Collect the result; no new charge |
| `collected` | With the usage record, after the result is stored | Reuse the stored result |

- Microsoft keeps results for 24 hours. Its pages disagree on whether that starts at submission or completion, so FDI counts from submission. After that the result is lost, and the same one-repeat rule applies.
- Azure's library can resend a submission by itself after some server errors. That is switched off for submitting, so every charge is known to FDI.
- Whether collecting a result is free is not stated by Microsoft, which bills by pages analysed.

### 6.3 Search entries, graph and facts

- Search entries keep their fixed ids, so a replay overwrites them. `index` also removes entries of that Report that are no longer in its chunks; today a changed split can leave old ones.
- Graph loading already replaces a Report in one transaction. Facts keep their fixed identity (ADR-0006).

## 7. Batches (admins only)

A Batch is a named set of Processing runs with an owner and a required spending limit in INR.

- **States:** draft, running, paused, finished. A pause records why: by a person, or the spending limit.
- **Filling:** upload Reports into a draft through the existing company upload, or add Reports FDI already holds. Uploads into a Batch skip the daily upload limit; the spending limit applies instead.
- **A Report FDI already holds** continues from what it is missing: steps never finished, stopped or with gaps, and whatever depends on them. Finished steps are not repeated because a prompt, model or step version changed. *Clarified in #227:* nor is a step with gaps, as its saved answers no longer match and all of it would be paid for again. Its result and its gaps stay, and the Report ends `with_gaps`. If its inputs changed too, its result belongs to another reading of the Report, and it is made again. A Report with nothing missing, or with an open run, is refused with the reason. Reprocessing on purpose stays a separate action.
- **Pause:** no new step starts. A model step stops after its current call and returns to the queue; other running steps finish.
- **Spending limit:** no new paid call starts once recorded spending reaches it, and OCR does not start if its estimate would pass it. Free steps continue. Raising the limit allows Resume.
  - *Clarified in #228:* what counts is the cost recorded in the Batch's Processing runs and the estimate of each PDF that Azure has or may have. A PDF is paid for by the run that sent it: a Batch that only collects the result of an earlier run pays nothing. If Azure reads a different number of pages than was estimated, the cost is corrected, also when the estimate was counted already.
  - A step whose answers are all saved costs nothing. So at the limit each model step is tried once; the first question without a saved answer sends it back to wait for Resume. A pause by a person holds everything back but the OCR that Azure has accepted. A person can also pause a Batch that is at its limit; from then on it is theirs, and its free steps wait too.
  - Resume is refused while the limit is not above what counts, or leaves less than the next step needs. The next is the first, in the order they are sent, of those that wait for the limit: a PDF needs what it is expected to cost, and a question to a model any room at all. If a person had paused the Batch, Resume ends that pause all the same: the Batch then waits at its limit, and its free steps go on. The Batch shows by about how much the limit must be raised, and the Audit log what was left and what the PDF needed. A Retry that costs money is refused too if it would open a finished Batch again. A Retry whose estimate is above what is left is not refused: the Batch stops when it gets there. Lowering the limit stops a running Batch at its next paid call.
- **Possible overspend:** the model calls already in progress, one per `azure` slot. OCR estimates in progress count as spent. (#228) A PDF costs more than its estimate only if Azure reads more pages than were counted.
  - The limit bounds the recorded spending, not the Azure bill. Azure may also charge for an answer that could not be saved, because Postgres was away for longer than the lease, and for a request that timed out. Neither is in the cost; the first is logged (`paid_call.not_saved`).
  - With `FDI_STEP_LIMIT_TOTAL` above 2, more than one step of a Batch runs at once. Then the estimate of a PDF that is being read can stop another step, although the real cost would have left room (most of all at 500 assumed pages). Nothing is lost: once the PDF is read, Resume goes on without a higher limit.
- **OCR estimate:** page count × the configured price. The page count is read from the PDF with a small new library (`pypdf`); if unreadable, 500 pages are assumed. *Clarified in #228:* the pages are counted when the PDF is sent, and no PDF is opened in a request. Until then the estimate shown for a Batch takes 500 for each Report that was never sent, which is more than most have. A Report that was read costs nothing.
- **Retry from the Batch** (clarified in #227) is paid for by the Batch, which runs again if it had finished. A cost has to be accepted as on the Report's page, and then it also pays for a gap whose prompt, model or version has changed. A Retry from the Report's page is not the Batch's. While one of the two is open, the other is refused. It does not count among the admin's 20 retries a day (§5.2): the Batch's limit bounds it.
- **An accepted cost can go stale in a paused Batch:** the Retry waits there, and a prompt or model that is published meanwhile changes what it costs once the Batch is resumed. The spending limit bounds it (#228): the Batch stops there, whatever was accepted.
- A Report counts once in its Batch, as its last run there ended; its cost there is that of all of them.
- "Reports ahead" counts those that go first: for an everyday Report the earlier everyday ones, for one in a running Batch all everyday ones and the earlier ones of running Batches, and those of paused Batches that still go on: at the limit with a free step, or with OCR that Azure has accepted.
- **One stopped Report never stops the Batch.** A Batch finishes when every Processing run has an outcome.

E2 proves Batches with fake Azure responses. E3 uses them to load real companies.

## 8. Requests

- `Idempotency-Key` is accepted when creating or starting a Batch, on Retry, and on every request that starts an agent run or API job. The screens always send one.
- Same key, user and route within 24 hours returns the first response. The same key with different content is refused with 409.
- Without a key, requests behave as today. Uploads are already safe by checksum.
- Uploading a PDF whose processing stopped returns that Report and its Retry option. It does not restart by itself.

**Daily quotas** move from Redis to a Postgres counter with the same limits and headers. Processing tasks stop storing Celery results. A Redis outage then no longer blocks uploads or processing.

## 9. What people see

**Report status**

| Status | Example |
|---|---|
| Waiting | "Waiting to start. 3 Reports ahead" |
| Waiting, in a Batch that holds it back (added with #227) | "Waiting for the Batch "Ten banks" to start" or "Waiting: the Batch "Ten banks" is paused". Nothing else is given as the reason: not the Reports ahead, a service that is away, or the time of the next attempt. OCR that Azure has accepted goes on while the Batch is paused, so it is shown as in any other Report |
| Waiting, in a Batch at its spending limit (added with #228) | "Waiting: the Batch "Ten banks" has reached its spending limit". Only once every step that is left has to pay. A free one, or OCR that Azure has accepted, is described as usual |
| Processing | "Reading sections: 412 of 1,040" |
| Retrying | "Azure is busy. Trying again at 14:05 (attempt 2 of 5)" |
| Waiting for a service | "Azure has been unavailable since 13:40. Continues by itself" |
| Finished | "Search ready. Figures ready" |
| Finished with gaps | "Search ready. Figures incomplete: 3 groups of lines could not be read" + Retry |
| Stopped | "This PDF could not be read. Upload another copy" or "Stopped after 5 attempts" + Retry |
| Stopped, a wrong or expired Azure key (corrected with #224) | "Azure refused access. An admin needs to check the connection" + Retry |

- **Search** and **Figures** are always shown separately. Each is ready once its last step (`index`, `facts`) has succeeded with something usable. `facts` finishing while Awaiting confirmation does not count.
- **Reprocessing keeps the Report in use.** Earlier search entries and figures stay ready, marked "Updating". If the new run stops: "Update failed. Earlier results are still in use" + Retry.
- Finished with gaps: nothing left to run, at least one of the two is usable, and something is missing. Stopped: neither is usable.
- Another stopped step, such as `quality`, is also named as a gap.
- Raw error text is shown to admins only. The step list comes from the API, replacing the copy in `frontend/lib/stages.ts`.
- Invitees keep today's upload and gain Retry.

**Batch screen** (admin area)

```
IT services FY2024-26            Running        [Pause]
Spent INR 2,140 of 5,000 limit
Finished 6   With gaps 1   Stopped 1   Processing 2   Waiting 5

Report            Status                Time     Cost
TCS FY2025-26     Finished              38 min   INR 412
Infosys FY2024-25 With gaps: figures    41 min   INR 388   [Retry]
Wipro FY2025-26   Stopped: unreadable    2 min   INR 0     [Retry]
```

Both screens cover empty, loading, partial and error states. A "Stopped steps" tab (§5.2) also shows breaker states.

## 10. Measuring

**The failure suite and baseline come first, on unchanged code.** They extend `backend/tests/harness` and `scripts/failure_matrix.py`, with real worker processes, throwaway containers and fake Azure services. No paid calls.

| # | Fault | Must end in |
|---|---|---|
| F1 | Worker killed during a local step | Recovered |
| F2 | Worker killed during `semantic` | Recovered; at most 1 call repeated |
| F3 | Worker killed after OCR was accepted | Recovered; no second OCR charge |
| F4 | Worker killed while OCR was being sent | One repeat, both charges counted |
| F5 | RabbitMQ restarted, and RabbitMQ emptied | Recovered |
| F6 | Postgres down mid-step and at the finish | Recovered |
| F7 | MinIO down; Milvus down | Recovered without using up attempts |
| F8 | Azure 429, timeout, 5xx, long outage | Recovered; breaker opens and closes |
| F9 | Azure refuses: bad PDF, wrong key | Stopped with a reason, no retry |
| F10 | Same message delivered 5 times | One execution, no duplicates |
| F11 | A step that always fails, and one that kills its worker | Stopped with a reason |
| F12 | Last of several parallel inputs lost | Recovered |
| F13 | 20 uploads at once | All finish; an ordinary upload is not stuck behind a Batch |
| F14 | A stored result deleted, with and without saved answers | Rebuilt at no cost; or stopped with the cost shown |
| F15 | A worker that wakes after losing its lease | Writes nothing |
| F16 | Redis down | No effect on uploads or processing |
| F17 | Two APIs, relays and workers; one of each killed | No loss, no duplicates |
| F18 | Batch of 10, a worker killed partway | All 10 have an outcome |
| F19 | Pause, spending limit, Resume | Stops within one call per slot; continues from there |
| F20 | Report deleted during processing | Run cancelled and its cost kept; no rows, files or search entries of the Report remain |
| F21 | Company corrected while `facts` is running | Facts end under the corrected Company |

After each: nothing is left `running`, and facts, search entries and paid answers have no duplicates.

| Measure | Baseline | Target (proposed) |
|---|---|---|
| Faults that end in recovery or a clear stop | Recorded first | 100% |
| Reports completed, for faults that should recover | Recorded first | 100% |
| Recovery after a killed worker, default settings | Recorded first | Next attempt starts within 3 minutes |
| Paid calls repeated after a kill | Up to 1,122 seen in one `semantic` step | At most 1 per running step |
| Throughput, 10 Reports without faults | Recorded first | No more than 5% slower |
| Slowest time per Report (p95), without faults | Recorded first | No more than 5% slower |

- One command prints before and after, extending `failure_matrix.py`.
- The split lanes, circuit breakers and repair check each have a setting. Each is measured on and off, and **removed if it does not help**. For breakers that means Reports needing a manual Retry after an outage; for the repair check, faults the other mechanisms miss.
- Fake response times come from recorded durations, scaled down so each scenario stays short. Real Report times are only a rough reference: 5 Reports, one disturbed by an Azure outage.
- In normal use, every Processing run keeps its times, attempts, failures and cost in Postgres. The relay alerts on stopped steps, open breakers and an ageing queue.

## 11. Rollout

Each stage can be released alone and is measured before the next.

1. Failure suite and baseline. No behaviour change.
2. Tables, leases, transactional next steps, sweep, repair check, and filing and facts as steps.
3. Failure types, retries, stopped steps, breakers.
4. Saved answers, OCR operations, gaps.
5. Report status and Retry.
6. Batches and their screen.
7. Quotas in Postgres, idempotency keys.
8. Split lanes, if measured better.

- Migrations add tables, columns and indexes, and loosen one column. The earlier version still runs on the new schema.
- The stage 2 migration closes the 3 old `running` rows as `interrupted`. It does not re-run them, and the 15 failed rows stay as they are.
- Old Reports get no Processing run, so nothing is reprocessed. Their status is worked out from existing records.
- For one release the old `fdi.run_stage` message is still accepted and turned into a request.
- **Rollback:** stop the workers, run a supplied command that closes open rows, deploy the earlier version, then reprocess what was open.
- Worker services in the development compose file get the restart policy production already has.
- A real, paid check of one Report needs separate approval.

## 12. The 13 rules

| Rule | How it is met |
|---|---|
| 1 Traceable | Sources are unchanged; every attempt, answer and charge links to its Report and step |
| 2 Calculated | Not affected: no figure is calculated differently |
| 3 Honest gaps | Finished with gaps names what is missing; failed calls are no longer stored as final |
| 4 Measured | §10. Existing extraction and answer scores must not drop; checked with stored results, without paid calls |
| 5 Tested under failure | F1-F21 |
| 6 Safe | Report text stays untrusted. Saved answers are data and are checked like new ones |
| 7 Costed | Cost per Report and Batch, a spending limit, and no repeated charge beyond §6 |
| 8 Usable | §9, with browser journeys for upload to finished, Retry, and a Batch paused and resumed |
| 9 No parallel architecture | Extends `documents`, `jobs`, `usage` and the relay. No new module |
| 10 Product validated | Supports W1 and W2: upload a Report, see what is ready, and research it. No new analyst deliverable |
| 11 Reproducible | Saved answers with their versions make a rebuild give the same result |
| 12 Permission consistent | Batches and stopped steps check for an admin on the server; Retry follows the same rule in every route |
| 13 Observable | Time, attempts, cost, completion and failure kind for every Processing run |

## 13. Calls made here, for you to check

1. The queued step row acts as the outbox entry, instead of adding a topic to `outbox_event`.
2. Quotas move to Postgres, and idempotency keys also cover chat questions and extraction runs. This goes slightly beyond report processing, because you asked for it app-wide.
3. Any Invitee may press Retry, up to 20 times a day, with the cost shown if OCR must be repeated.
4. A long outage: a step waits up to 24 hours before it stops.
5. A Batch's spending limit is required and has no default.
6. All attempt counts, time limits and lane limits are settings; the numbers here are starting points.
7. Rebuilding a lost result is automatic only when it is free; otherwise it stops for a person, following your OCR decision.
8. Adding a Report FDI already holds to a Batch only fills in what is missing. It never repeats finished paid steps.
9. Awaiting confirmation counts as finished with gaps in a Batch.
10. A deleted Report's cost stays in the Batch's total.
11. An ADR ("Report steps are leased and dispatched from Postgres") is written with stage 2.

**Left to the builder:** column types, index names, module file layout, the heartbeat thread's connection, screen wording and layout details.
