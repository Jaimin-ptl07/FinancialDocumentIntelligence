---
status: accepted
---

# LangGraph is the agent runtime, and it runs inside Celery on its own pool

An Agent run is a LangGraph graph, executed by a Celery task (`fdi.run_agent`) on its own queue (`fdi.agent`) and worker pool (`agent-worker`). Celery is the durable execution boundary: delivery, redelivery and time limits. LangGraph is the workflow inside it: steps, parallel branches, checkpoints and interrupts. The runtime around the graph enforces everything that bounds a run. That covers budget, cancellation, Approvals and the lease, and none of it is left to the model. This decides the design's ADR-001 and ADR-004 for S6 (#35).

## Decisions

- **One lifecycle interface** (`fdi.pipeline.agent_runs.AgentRunService`): `submit`, `execute`, `cancel`, `decide_approval`, `resume`. The API and the worker call only these.
  - **Graphs plug in as specs.** `GraphSpec` is a budget profile, Agent tasks, `build`, `initial_state` and `outcome`.
  - **S6 ships one graph, `ask`.** It is today's seven-tool `/ask` loop re-hosted as a single agent: `agent` (one model call) ⇄ `tools` (that call's tool calls). Each is one checkpointed step.
- **`/ask` answers exactly as the loop did.**
  - It uses the same prompt, the same tool schemas in the same order, and the same messages call for call. Tool results are replayed from the audit as stored JSON, so key order is preserved: `json`, not `jsonb`.
  - The exhaustion answer is the same, and the job body is the same.
  - An integration test runs one scripted model through both implementations and asserts that every message list is identical.
  - `POST /ask` keeps its contract: a job id, polled. The job and the run commit together, and the run moves the job to its terminal status.
- **Budgets are enforced by the runtime between steps** (`fdi.core.agent_runtime.budget_stop`, pure):
  - Design §4.1's defaults come from configuration and are snapshotted per run at submit.
  - Exhaustion ends the run as `completed_partial` with its best answer and the reason.
  - **`/ask` has its own profile.** Its step budget is `max_rounds` (default 5), and its tool-call cap is `FDI_AGENT_ASK_MAX_TOOL_CALLS` (default 25), not the specialist default of 8. Today's loop has no tool cap, and 4 of the 96 S1 baseline items made 9 calls, so a cap of 8 would change their answers.
- **Cancellation and Approvals are runtime mechanisms, not prompts.**
  - **Cancel** sets a flag. The run's next guard raises before any model or tool call. A run not held by a worker (queued, or waiting on an Approval) is cancelled at once.
  - **Approvals.** A tool's write class (design §13.2) decides whether it needs one. A consequential write creates an Approval and pauses the graph with LangGraph's `interrupt`. Deciding it re-dispatches the run.
  - **The decision is read from `agent_approval`, never from the interrupt's resume value.** A resumed step re-runs from the top and skips the calls it already made, so positional resume values would map to the wrong call.
- **Idempotent per delivery.**
  - A worker claims `(run id, dispatch version)` with a conditional update. It wins only if the run is queued, or running under a stale lease.
  - Every later write is conditional on its lease token, so a duplicate, superseded or lost-lease delivery writes nothing.
  - Each tool call is recorded on `agent_tool_invocation`, unique per (run, step, model call id). A resumed step skips the calls it finds there.
  - Checkpoints are written with `durability="sync"`: a step's checkpoint commits before the next step starts, so a killed worker loses at most the step it was in.
- **Run events are rows** (`agent_event`). Each has a per-run, gap-free sequence number, is NOTIFY-announced, and is streamed over SSE with `Last-Event-ID` resume.
  - Payloads are flat scalars: stages, tool names, counts and statuses.
  - Neither tool arguments nor model text is ever included. The final answer is read from the run.
- **Layering.**
  - Graphs, nodes and the lifecycle live in `pipeline`.
  - The checkpointer and the NOTIFY listener live in `platform`.
  - Budget arithmetic and event payloads live in `core`, which may not import `langgraph` (an `.importlinter` contract, checked by planting the import).
  - Nodes call FDI's own `AgentClient` seam, not LangChain model wrappers.
- **Workers.**
  - The agent pool is its own compose service, `agent-worker -Q fdi.agent`. It has its own concurrency (`FDI_AGENT_WORKER_CONCURRENCY`), its own Celery soft and hard limits (1200/1260 s, above the 900 s wall-clock budget), and its own memory limit.
  - The pipeline worker consumes only the default queue.
  - Stage, job and agent tasks build their clients through one seam (`fdi.workers.composition.task_runtime`).

## Considered Options

- **LangGraph inside Celery** (chosen).
- **LangGraph Platform / a LangGraph server.** It has a managed runtime, but it is a second execution plane beside Celery, with its own deployment, and its persistence is outside our Postgres.
- **A hand-written state machine.** It has no dependency, but checkpointing, parallel branches and interrupts would be ours to build and prove.
- **One node that runs the whole `/ask` loop.** It is simpler, but nothing is checkpointed mid-run, so a crash repeats every model call.

## Consequences

- **Measured LangGraph 1.2.24 resume semantics before building, and pinned them in tests.**
  - After a failed step, LangGraph re-runs only the failed branch. Parallel siblings that finished, including `Send` fan-out, are not repeated.
  - An interrupted node re-runs from its top. Hence the per-call dedupe and the DB-read Approval decision above.
- **The model call of a step that never checkpointed is made again on resume.** It is real spend, recorded as such.
- **`langgraph`, `langgraph-checkpoint`, `langgraph-checkpoint-postgres`, `psycopg` and `psycopg-pool` are pinned exactly.** Upgrading them is a reviewed change with the resume tests re-run.
