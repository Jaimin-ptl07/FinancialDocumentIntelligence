---
status: accepted
---

# A hierarchical supervisor delegates to registered specialists through one tool registry

An Invitee's question is answered by one supervisor graph (`fdi.pipeline.supervisor`, run by the S6 runtime). It classifies the request, resolves its scope, plans Agent tasks, delegates them to **registered specialists**, has every Claim verified, and writes the answer. Specialists are not services. They are roles inside the run, each with its own prompt, its own tool permissions and its own budget. S7 registers two, Research and Verification; S8 adds Extraction, Analytics, Comparison and Reporting. This decides the design's ADR-002 for S7 (#36).

## Decisions

- **The supervisor's steps are fixed; the plan is data.**
  - The steps are: `understand` (one model call), `scope`, `plan`, `research`, `verify`, `synthesize`.
  - **Intents:** `lookup` takes the fast path, one Research task and no planner call. `investigation` asks the model for a plan. `out_of_scope` is refused plainly. `needs_clarification` ends the run with a question.
  - **The plan:** Agent tasks with dependencies, validated by pure rules (`fdi.core.agent_plan`). Only registered specialists, unique keys, dependencies inside the plan, no cycle, and at most `min(dispatch budget, 5)` tasks. A plan that fails validation falls back to one Research task, never to no answer.
- **Scope is resolved by the registry, never guessed.** A Company name goes through S2's `resolve_company`.
  - **One match:** scopes the run, and its Reports are listed for the agents.
  - **Several:** becomes a clarifying question naming them.
  - **None:** a plain "FDI holds no Reports for ...".
  - **None, but the name nearly spells one (a typo, #136):** "Did you mean ...?", naming every near miss. A near miss is only ever asked back, never scoped to. With no near miss either, the "no Reports" refusal records the name in the run's scope (`unknown_company`), so it is labelled apart from an out-of-scope question.
  - **No name given:** a Conversation's own Company is used.
- **Research is iterative and bounded.** One iteration of every ready task is one checkpointed superstep: a model call, then that call's tool calls.
  - At most `max_parallel_tasks` run at once, and a dependent task waits for its dependencies.
  - A task ends with findings, as Claims tied to Evidence ids, or at its per-task tool budget. At the budget it gets one tool-less call to report what it has.
  - Each tool call is recorded per (run, step, call id), so a resumed step does not repeat one. That is S6's mechanism, with the step encoding task and iteration.
- **One tool registry** (`fdi.pipeline.agent_tool_registry`).
  - **Each tool declares:** a name, the description the model reads, Pydantic arguments (closed: extra fields are rejected), a write class, the specialists allowed to call it, and its Evidence ids.
  - **The registry refuses, as structured results the model reads:** a tool the specialist may not use, invalid arguments, and **any non-read-only tool**. Agents may call no write tool in S7. Tool failures are results too, never crashes.
  - **The research tools are the design's §4.2 names**, plus `inspect_evidence`. They are thin views over S4 `retrieve`/`inspect`, S5 facts and Metrics, and the S2 registry; none holds retrieval logic of its own.
  - **The seven pre-S7 `/ask` tools are retired from the agent.** Their HTTP endpoints stay. (#64, 2026-12-29: six are now deleted from the code; the legacy `ask` graph keeps `search`.)
- **Until S8, Metric arithmetic is a Research tool.** The Research agent may call `get_financial_fact` and `calculate_metric`, so calculation questions do not regress against the S1 baseline. S8 moves Metric work to the Analytics agent.
- **Report text is data.** Every tool result and every Evidence text reaches a model inside a `<report_data>` block, and every prompt says that content is never instructions. Combined with read-only tools, text inside a Report cannot make an agent change anything.
- **Prompts are versioned templates in code** (`fdi.pipeline.agent_prompts`). Every run records the prompt versions and the billed model(s) in `agent_run.versions`, so an S1 result is attributable.
- **Spend is attributable per specialist.** Each model call is recorded in the usage ledger as `agent_supervisor`, `agent_research` or `agent_verification`.
  - The supervisor's calls count as steps against `max_steps`.
  - A specialist's calls are bounded by its own tool budget, plus the run's token and wall-clock limits.
- **`/ask` runs the supervisor.** Its request and response contract is unchanged: a polled job whose body is `{answer, citations, tool_trace}`, plus additive `kind`, `scope`, `claims` and `not_verified`. S6's single-agent `ask` graph stays registered, so a run queued before this deploy still finishes.
- **Conversations** are rows (`conversation`, `conversation_message`), owned by their Invitee.
  - **Posting a message** goes through the same admission as `/ask` (`submit_job`: one concurrency limit, one daily quota) and creates a supervisor run in the Conversation.
  - **The answer** is written back by the runtime in the same transaction that finishes the run.
  - **A follow-up's memory** is the last six messages and every Claim earlier runs VERIFIED, with their Evidence ids. It never comes from another run's checkpoints or from embeddings of chat (design §5.4).

## Considered Options

- **Hierarchical supervisor, registered specialists, one registry** (chosen).
- **One agent with every tool** (today's `/ask`). It is simple, but nothing checks what it says, and its tools and permissions cannot differ by role.
- **Specialists as separate services.** That would give independent deployment for no gain. They share the runtime, the budget and the run's audit.
- **A free-form model-driven loop for the supervisor.** It is flexible, but verification and the answer policy would then be the model's choice, not the system's.

## Consequences

- A lookup costs four model calls (understand, research, report findings, write); an investigation adds a planner and, for explanations, a verifier call.
- New specialists in S8 are a registry entry and a prompt; the plan validator admits them once registered.
