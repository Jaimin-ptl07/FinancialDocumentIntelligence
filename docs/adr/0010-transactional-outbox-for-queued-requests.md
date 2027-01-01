---
status: accepted
---

# Every queued request goes through a transactional outbox, and every consumer holds a lease

Until S6, a queued request was committed to Postgres and then published to RabbitMQ as a second step. A crash or broker outage between the two left a job `queued` forever. Now every Agent run and every API job is written together with an `outbox_event` row in one transaction, and only then published. Consumers are idempotent by lease, so publishing at least once is safe. This decides the design's §9.1 "transactional dispatch" for S6 (#35).

> The steps of Reports do not go through this outbox: their rows in `stage_run` are the queue ([ADR-0031](0031-report-steps-are-leased-and-dispatched-from-postgres.md)). It keeps serving Agent runs and API jobs.

## Decisions

- **Write, then publish** (`fdi.pipeline.outbox`):
  - **Fast path.** The API publishes the row it just committed (`OutboxDispatcher.flush`), so a healthy system dispatches as fast as before.
  - **Relay.** It publishes anything unsent. `fdi-agent relay` is a long-running compose service, `outbox-relay`, polling every `FDI_OUTBOX_RELAY_INTERVAL_SECONDS`.
  - **Row locking.** Rows are locked `FOR UPDATE SKIP LOCKED` while being published, so the fast path and any number of relays never publish the same row at once. A row is marked sent in the transaction that published it.
  - **Publish failures.** A failed publish is backed off exponentially, from 2 s to a 300 s cap, and never raised. The request is already durable, so a broker outage delays it instead of returning a 500.
- **At least once, so consumers are idempotent.**
  - **Agent runs** are claimed by `(run id, dispatch version)` under a lease. A duplicate, or a message superseded by a later dispatch, is a no-op. ADR-0008 describes the claim.
  - **API jobs** gained the same lease: `lease_token` and `heartbeat_at` on `api_job`. A delivery claims a job only while it is queued, or running under a stale heartbeat. Before S6, a redelivered running job was run again at once, even if its first worker was still alive.
- **Leases, and the stale sweep.**
  - A worker renews its lease every quarter of `FDI_AGENT_LEASE_SECONDS` (default 120) while it works. The renewal is a background task, and model calls run in a thread so the loop stays free to renew.
  - Every few ticks the relay re-owes runs and jobs `running` under a stale lease, so a lost worker's work resumes. A run resumes from its checkpoint; a job runs again.
  - A target that already has an unsent message is skipped.
  - A dead run whose cancel was requested is cancelled by the sweep, because no worker will.
  - So recovery from a lost worker never depends on the broker redelivering its message.
- **`/ask` enqueues its Agent run's outbox row, not the job's.** The job is created in the same transaction, and the run finishes it. `ask` messages queued before this deploy are still served by the old handler, which drains them.

## Considered Options

- **Outbox plus a polling relay plus leases** (chosen).
- **Publish inside the transaction.** A broker that accepted the message before the commit failed would deliver a request that does not exist.
- **Postgres LISTEN-driven relay.** It has lower latency, but the fast path already gives that, and polling is what makes the relay restartable and stateless.
- **Debezium / CDC.** It is production-grade, but it is a new piece of infrastructure for a one-table backlog.

## Consequences

- **A crash between commit and publish delays a request** by up to one relay tick. It never strands it. Tests: committed-but-unpublished is published later; a double publish executes once; a failed publish is backed off and retried.
- **A lost worker's run is recovered** within about one lease and a relay tick.
- **Deploy gains one service** (`outbox-relay`, about 256 MB) and one table.
