---
status: accepted
---

# Extraction and Research-report generation stay on the `fdi.agent` pool until a load test shows they must not

Design §15 proposed separate `fdi.extraction` and `fdi.reporting` worker queues. S10 (#39) asks for this to be decided by measurement, not assumption.

## Decision

- **No new queues now.** Agent-driven extraction (S8 runs S3's engine inside the Agent run) and Research-report generation stay on the `fdi.agent` queue and its `agent-worker` pool. Ingestion keeps the default queue.
- **The rule for changing that.** Run the load test (`scripts/agent_load_test.py`: N concurrent Agent runs while a Report ingests) against the deployed stack. Adopt `fdi.extraction` and/or `fdi.reporting` only if:
  - p95 Agent-run latency exceeds `--target-p95-run-seconds`, or
  - ingestion delay exceeds `--target-ingest-delay-seconds`.

  Both targets are set from the S1 baseline's per-item latency. The script prints the decision this rule gives.
- **The load test has not been run yet.** It calls Azure OpenAI for every run and Azure Document Intelligence for the upload, so each run is the user's decision. Until it is run, this ADR's decision stands on these grounds:
  - The two pools are already separate (ADR-0008), so agent load cannot starve ingestion workers.
  - Agent concurrency is bounded per Invitee (T7: concurrent-job cap) and by `FDI_AGENT_WORKER_CONCURRENCY`.
  - The Gated demo's expected concurrency is a handful of runs.

- **This is about Agent work only.** The steps of Reports can have two queues of their own, also off until measured ([ADR-0031](0031-report-steps-are-leased-and-dispatched-from-postgres.md)).

## Consequences

- No new compose service or queue route.
- If the load test says "adopt", it is a routing change in `fdi.workers.app.task_routes` plus a service. The tasks are already separate functions.
