---
status: accepted
---

# LLM traces with content go to a self-hosted Langfuse; Sentry stays content-free

ADR-0015 kept all content out of traces because Sentry is the export. To explain model behaviour we need the prompts and replies: why a research turn called no tool, why a specialist's findings were prose instead of JSON and were dropped, and which Evidence a turn was given to read (spec `docs/superpowers/specs/2026-12-02-llm-observability-design.md`, LLMOps Phase 1, epic #107). This partly supersedes ADR-0015's "No content by default".

## Decisions

- **OpenTelemetry is still the only instrumentation API.** It is configured only in `fdi.platform.obs.tracing`. Callers use `span`, `set_attributes`, `set_current`, `content`, `bind` and `inject`/`extract`.
- **A model call is a full generation.** The model-call policy's `model.call` span records the following.
  - **What was asked.** Operation, prompt name, version and hash, agent and step, the number of tools offered (0 means the model could not call one), and the tool choice.
  - **What came back.** The served model build, the response id, finish reasons, token counts, tool calls returned, and the reply kind (`tool_calls`, `content` or `empty`).
  - **Whether a reply that should be JSON parsed.** This is `fdi.llm.json_ok`, the silent-drop detector. A call that expects JSON says so in its `CallMeta` (`json_reply`). The client then parses the reply inside the span, exactly as the caller will.
  - **Status.** `ok` or `failed`, with `fdi.error_kind` when it failed.
- **Context provenance is recorded as identifiers only.**
  - `agent.tool`: Evidence ids and doc ids, plus how much of the result the model saw.
  - `service.retrieval`: the paths that ran and the top `doc_key:page`.
  - `agent.specialist` and the context and scope nodes: the size and makeup of the turn's context.
  - Two new spans: `verify.figures` (the deterministic checks) and `answer.policy` (the guardrail).
  - Span attributes may now be bounded lists of identifiers, at most 50 items of at most 128 characters each.
- **Content is on by default, for Langfuse only.** Prompts, replies, tool arguments and results go through `tracing.content()`. It is gated by `FDI_LLM_TRACE_CONTENT` (default on) and capped per attribute by `FDI_LLM_TRACE_CONTENT_MAX_CHARS` (default 200,000). A cut value is marked `[TRUNCATED n chars]`. Slice O3 adds the Langfuse span processor that exports these spans over OTLP to a self-hosted Langfuse inside FDI's deployment.
- **Content never reaches Sentry.** `init_sentry` installs a `before_send_transaction` scrubber. It deletes every `CONTENT_KEYS` key and every `langfuse.observation.input/output` key from each span's `data`, from `contexts.trace.data` and from `contexts.otel.attributes`. A unit test enforces this.
- **The allow-list stays.** A new span attribute still has to be added to `SPAN_KEYS`. Anything else raises.

## Consequences

- **Langfuse is treated like the application database,** because it holds Invitee questions and Report text:
  - self-hosted only, as its own compose stack (`fdi-obs`) with its own stores;
  - the same 180-day retention as agent activity;
  - an admin-only UI bound to localhost or an admin allow-list.

  Moving it to a managed or third-party host means re-deciding this ADR.
- **Content spans reach Sentry's processor today, but the scrubber removes the content.** Until O3, the spans carry content, but only the in-process exporters see it.
- **The `AgentClient` protocol is unchanged.** Whether a reply should be JSON travels on `CallMeta`, which every client already requires (O1).

## Considered Options

- **Self-hosted Langfuse, with Sentry scrubbed** (chosen). It is built for LLM traces (generations, prompts, sessions, scores), takes OpenTelemetry over OTLP, and keeps content inside our deployment.
- **Content in Sentry.** This would send Invitee questions and Report text to a third party. Sentry also has no notion of a generation or a prompt version.
- **Set `json_ok` from the caller, after the call returns.** By then the `model.call` span has ended, and OpenTelemetry ignores attributes set on an ended span. Parsing inside the span, using the same `json_object`, gives the same answer at the right time.
