---
status: accepted
---

# The steps of a Report are leased and dispatched from Postgres

Until E2 (#15), a step of a Report existed only as a message in RabbitMQ until a worker began it, and nothing repeated one that failed or was lost. A crash between two steps ended a Report's processing without a trace, and a crash inside `semantic` threw away up to 1,122 paid answers. Now every step is a row in `stage_run` before it is sent, and a worker holds it under a lease. This is ADR-0010's pattern, with the row itself as the outbox.

## Decisions

- **The row is the queue.** A step is `queued` with the time it is due. Its message carries only its id. RabbitMQ can lose, repeat or delay messages: a step that is not `queued` any more starts nothing, and one that no worker started is sent again.
- **One transaction ends a step and queues what follows**, with its charges, or with its next attempt. So nothing is lost between two steps. Locks are always taken in one order: the Report, then its rows.
- **A lease decides who works.** The worker renews it, and Postgres' clock judges it. A worker that has lost it writes nothing; the relay queues the step again.
- **Whoever commits also sends.** The API and the workers send what is due at once; the relay (`outbox-relay`) does what they miss. How many steps run at once is a limit counted in Postgres, checked when sending and again when claiming, as messages can be old.
- **Failures are classified, and only what can succeed is tried again**, with a wait and a number of attempts for each kind. The rest stops with a reason and waits for a person, who sees the cost first.
- **While a service is away, the steps that need it wait** and use no attempts. One step at a time tries it (`service_health`, shared by all workers).
- **What is paid for is saved as it arrives**: each model answer (`paid_answer`) and each PDF Azure has accepted (`ocr_operation`), before anything else is done with it. Where it cannot be known whether something was charged, FDI repeats it at most once by itself.
- **A Batch is a set of Processing runs under one spending limit.** Everyday uploads go first, and the limit is asked before each paid call.
- **Two lanes are built, and off.** `FDI_SPLIT_LANES` gives the steps that wait for Azure a queue, a worker and a limit of their own. A step's lane follows from the step, and one lock covers all lanes, so the setting can change with steps queued.

## Considered options

- **Track steps in Postgres, with a periodic repair check as a safety net** (chosen).
- **RabbitMQ and Celery retries.** Less code, but what failed sits apart from status and cost, the next step can still be lost, and pausing a Batch needs Postgres anyway.
- **Only the repair check.** It cannot tell a slow step from a lost one, and has no waits, attempts or Batches.
- **A workflow engine.** A second pipeline beside this one, and another service to run.

## Consequences

- **Processing waits while Postgres is away**, and needs `outbox-relay`.
- **Each step costs a few more short transactions**, and a worker process one more connection.
- **A release from before this does not know queued steps.** Going back to one needs `fdi-agent close-open-steps` first ([release checklist](../operations/release-checklist.md#steps-of-reports-sent-from-postgres-216)).
- **The spending limit bounds what FDI has recorded**, not the Azure bill.
- What to do when something stops: [report-processing.md](../operations/report-processing.md).

## Measured

Before: 8 of 32 failure scenarios passed. After: 36 of 36, in each of 3 runs, and ten Reports at once are done 63% faster ([the measurements](../operations/failure-matrix/2027-01-02-e2-after.md), with a fake Azure). What they decide, by the rule that a part stays only if it helps:

| Part | Result | Decision |
|---|---|---|
| Two lanes | With 4 places both times, ten Reports at once are 7% slower, and an upload during a Batch is done 8% sooner | Open: the owner's |
| Repair check | No clear difference in speed. No scenario needs it: all pass without it too | Open: the owner's |
| Circuit breakers | Half an hour's outage: 0 of 10 Reports needed a Retry with them, 10 of 10 without | They stay |
