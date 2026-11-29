---
status: accepted
---

# Agent activity is drawn inline from bounded Run events; a rejected Approval ends the run's work

UX4 (#85, epic #90) moves an Agent run's activity out of the Research chat's side panel and into the reply, as Claude web shows its thinking and tool use. The Invitee sees the plan tick off, each specialist work through its tool calls, and any Approval asked and decided in place. ADR-0019 already interleaves a Conversation's Run events with its `answer.*` events in order. This ADR decides what those events carry, and what a decision does.

## Decisions

### The events carry what the block draws, so it needs no second request

The block is a pure fold over the Conversation's event feed (`frontend/lib/activity.ts`). A reload replays the persisted events and draws the same block. So every field the block shows travels in the event:

| event | adds (UX4) |
|---|---|
| `plan.created` | `task_keys`, `task_specialists`, `task_titles`: the checklist, in plan order, with the deferred report last |
| `task.started` | `agent`, `title`, and `key` (the plan item it carries out; a retried step starts a new task under the same key) |
| `task.completed` | `agent`, `title`, and a bounded `error` |
| `tool.started` / `tool.completed` | `call_id` and `task_id` (a row is keyed by task, step and call id, and nests under its task), `args` (an argument summary), and on completion `preview` (a result preview) and always `duration_ms` |
| `approval.requested` | `reason`, `impact`, `summary` (the stored arguments summary), `tool`, `agent`, `call_id`, `task_id` |
| `approval.decided` | `note`, `action`, `decided_by`, `decided_by_email` |

- **The shapes are a contract.** `fdi.api.v1.run_events` declares them as models (`extra="forbid"`). `fdi.api.v1.openapi` adds them as components to the committed OpenAPI document, so `lib/api/v1.d.ts` carries them and the reducer is typed against them. A renamed field fails the frontend's typecheck as well as `tests/unit/test_run_event_contract.py`. `tests/integration/agent_runtime/test_agent_activity.py` validates the events a real run persisted against the same models.
- **No route returns these models by name.** An event's `payload` stays a free-form object on the wire, because a newer backend may add event types. The reducer treats a missing field as absent, so a run recorded before UX4 still draws: its tool calls gather under one step.

### Bounded and structural, never the model's draft

The rule "event payloads never carry model prose" (`fdi.core.agent_runtime`) stands, with one bounded, deliberate addition. The helpers that fill these fields are pure and live in `fdi.core.agent_runtime`:

- **`task_title`**: a task description's first line, at most 120 characters. The planner writes the description, so this is model text. It is also the text `GET /agent-runs/{id}/tasks` has always served, and it names the work, not a finding. It never holds a figure that reaches an answer: answers are written only from verified Claims (ADR-0012).
- **`tool_argument_summary`**: `key=value` in key order, at most 160 characters. A list shows as its length and a mapping as `{…}`. Text is quoted only when it is at most 48 characters (an id, a concept, a fiscal year, a search phrase). Longer text shows as its length, and is never cut mid-sentence, because a cut draft could put an unverified figure on screen. The Reporting agent's arguments are its draft report, so every string in them shows only as its length (`quote_text=False`).
- **`tool_result_preview`**: the error when there is one. Otherwise the first six top-level fields: a list as its count, a mapping as its field count, a number or short string as itself, and longer text as its length. At most 300 characters. It never includes the Report's text or model prose.
- **An Approval's `reason` and `impact`** are deterministic sentences written by the tool's gate (`Gate.reason`, `Gate.impact`). For example: "This extraction reads 40 values, more than the 20 FDI reads without asking." Each is at most 300 characters. A consequential tool with no gate of its own says that it changes data FDI holds.

### A decision carries an optional note

`POST /agent-runs/{id}/approvals/{approval_id}` accepts `note`. A blank note is no note, and one over 1,000 characters is refused with 422. The note is kept in four places:

- **`agent_approval.note`**: migration 0030, with a CHECK as the backstop.
- **The `approval.decided` Run event**: the chat shows who decided, when, the decision and the note.
- **The `approval.decided` Audit event's `details.note`**: ADR-0018; the backfill copies it too.
- **`agent_run_summary` approvals**: the `/audit` drawer shows it.

### Rejecting an Approval ends the run's work

Before UX4, a rejection stopped the `/ask` graph, but under the supervisor the specialist was only told "rejected; do not retry" and the run carried on. An Invitee who rejects an action expects the run to stop, so a rejection is now an ending stop for the supervisor (`_ENDING_STOPS`):

- the task is cancelled (`stopped: approval_rejected`);
- nothing more is dispatched;
- the answer is written from what was verified, so the writer still runs. This is what separates a rejection from a hard stop (tokens, wall clock, spend cap).

The run ends `completed_partial` with `stop_reason = approval_rejected`, and the block explains why.

### The right panel is for Evidence and reports only

The chat's "Activity" side tab and its S9 timeline are retired from Research. `components/research/Timeline.tsx` stays: it is the drawer body of an Agent run on `/audit` (#89), where a run is read after the fact. A failed or cancelled run shows its error inline, with Retry (ask again) and Resume (the existing `POST /agent-runs/{id}/resume`, failed runs only).

## Considered options

- **Fetch tasks and tool invocations on expand** (`/agent-runs/{id}/tasks`, plus a new invocations endpoint). Rejected. It costs a round trip per reply, it does not stream, and a reload of a long Conversation would fan out one request per run. The events are already persisted and replayed.
- **Put the full validated arguments and result in the event.** Rejected. Arguments are model output and results hold Report text: both are what the payload rule exists to keep out, and both are unbounded. The invocation row keeps them for the run's own view.
- **Keep the supervisor's "rejected; carry on" behaviour.** Rejected. A run that goes on after a "no" looks, inline, like it ignored the Invitee. `/ask` already stopped.

## Consequences

- `agent_event` rows grow by a few bounded strings per task and tool call (at most about 460 characters a tool call). They age out under S10's activity retention, like every other event.
- Every new event field the block depends on must be added to `fdi.api.v1.run_events`, followed by regenerating the OpenAPI snapshot. Otherwise the snapshot test fails.
- A run that the Invitee rejected now answers from less. That is the intent, and `stop_reason` says why.
