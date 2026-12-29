# LLM observability (LLMOps Phase 1): design spec

- **Status:** proposed, 2026-12-02
- **Phase:** LLMOps Phase 1, the observability foundation. Phase 2 (prompt and model registry) builds on the metadata this phase starts recording.
- **Supersedes in part:** ADR-0015's "no content anywhere" rule. A new ADR-0024 records the replacement; see §6.
- **Related:** ADR-0008 (agent runtime), ADR-0011 (supervisor), ADR-0015 (OTel to Sentry), `docs/superpowers/specs/2026-07-28-costing-feature-design.md` (usage ledger).

## 1. Problem

FDI can explain *infrastructure* behaviour, but it cannot explain *why a model produced a given output*:

| Question | Today |
|---|---|
| What did the model see, and what did it return, for this answer? | **Not recorded anywhere.** The prompt text is not stored; the reply is stored only when it became an answer. Tool results are stored (`agent_tool_invocation`), but the assembled messages are not. |
| Which prompt version and which model build produced it? | The run records prompt versions as one map (`agent_run.versions`), not per call. Non-agent prompts (semantic, extraction) have no version at all. The model *build* returned by Azure (`resp.model`) is discarded. |
| What did each step, task and prompt cost? | `llm_usage_event` has `source` and `agent_run_id`, but no task, step or prompt. Understand, plan, verify and synthesize are all `agent_supervisor`. |
| Why did the call fail, and how often do calls fail? | Failed calls (`ModelCallFailed`) write **no ledger row**. Retries appear only in logs. |
| A trace waterfall of a slow run | Spans exist, but `FDI_SENTRY_DSN` is unset, so they are dropped. |
| Did the agent behave well (tools used, claims verified, answer replaced)? | Stored per run, but never aggregated or attached to a trace. |

Known incidents that this phase would have made visible within minutes:
- the "0 tasks / 0 tool calls" research runs (GPT-4.1 answering without calling a tool)
- specialist replies that were prose instead of findings JSON, silently dropped (`claims=[]`)

## 2. Goals and non-goals

**Goals**

- G1. Every model call in every workflow (agent, extraction, semantic, FOG mapping, eval judge) is one **generation** observation. It carries the operation, prompt name and version (or hash), deployment, model build, parameters, tokens, latency, attempts, finish reason, status and error kind.
- G2. Every Agent run is **one trace**: API request → run → graph node → specialist task → model call / tool call → retrieval. The trace is grouped by Conversation (session) and Invitee (user).
- G3. You can see **what the model saw and said** (messages in, content or tool calls out) in a self-hosted LLM trace UI. That content is kept inside FDI's own trust boundary.
- G4. **Context provenance per call:** the Evidence ids, Reports and pages each tool returned, and therefore what entered the next model turn.
- G5. The **usage ledger** can be joined to traces and broken down by operation, prompt, task and step. Failed calls are recorded too.
- G6. **Run-quality scores** are attached to each trace, computed deterministically with no LLM: verified ratio, answer-policy replacement, zero-tool tasks, budget truncation.
- G7. Observability can never fail or slow a run. If the trace backend is down, the run completes, and the trace is lost.

**Non-goals (later phases)**

- A prompt registry or editing prompts in a UI (Phase 2). Phase 1 only *records* identity: name, version, hash.
- Model routing, A/B testing, canary releases (Phase 2 and Deployment).
- Online LLM-as-judge on production traffic (Evaluation phase). The offline judge stays in `scripts/eval_answers.py`.
- Time to first token. FDI makes non-streaming calls; TTFT needs `stream=True` and is deferred (§11).
- GPU and serving metrics (vLLM, KV cache). These don't apply to a managed Azure OpenAI deployment.

## 3. Decisions

| # | Decision | Chosen | Why | Alternatives rejected |
|---|---|---|---|---|
| D1 | LLM trace backend | **Langfuse v3, self-hosted as its own compose stack**, separate from the application stack, on the same machine for now (the developer laptop) | Built for LLM traces (generations, sessions, scores, prompt linkage, cost); accepts **OTLP** natively, so FDI keeps OpenTelemetry as its only API; self-hosting keeps Invitee questions and Report text on FDI's box | Langfuse Cloud (content would leave the boundary); Arize Phoenix (weaker sessions and scores); LangSmith (vendor SDK, SaaS); Sentry alone (no conversation view) |
| D2 | Instrumentation API | **Keep `fdi.platform.obs.tracing` as the only OTel configuration point.** Add a second span processor that exports to Langfuse over OTLP/HTTP. No Langfuse SDK calls in application code, except the score push (D8). | One instrumentation, two sinks; ADR-0015's "one module configures OTel" rule holds; swapping backend later is a config change | The Langfuse Python SDK decorators everywhere (a second tracing model next to OTel) |
| D3 | Content policy | **Sentry: no content, unchanged. Langfuse: content on by default** (`FDI_LLM_TRACE_CONTENT=true`) in both environments, `local` and `prod`, capped per attribute. The Langfuse UI is **admin only** (§7.2). | Langfuse is self-hosted on the same box as Postgres, which already stores full tool results (`agent_tool_invocation.result`) and full answers (`conversation_message`). Content in Langfuse adds no new exposure. Sentry may be third-party, so it stays content-free. | Content off everywhere (doesn't meet G3); content in Sentry too (sends Invitee text to a third party) |
| D4 | Model-call metadata | A pure `CallMeta` value (operation, prompt, agent, task, step) **passed explicitly** to every `complete()` / `extract()` / `classify()` | Explicit, testable, visible at every call site; a test can make it mandatory | Inferring it from contextvars (hidden, easy to forget) |
| D5 | Prompt identity before Phase 2 | Agent prompts: existing `Prompt.name` + `Prompt.version`. **Every** prompt also gets `prompt_hash = sha256(template)[:12]`; prompts without a version get `version=0` + the hash | Reproducibility from day one, and an unannounced prompt edit shows up as a hash change. Phase 2 swaps the hash source for the registry. | Waiting for Phase 2 |
| D6 | Ledger | Extend `llm_usage_event` (migration 0033) and **record failed calls** | Cost and failure analysis in SQL, joinable to traces | A separate failures table |
| D7 | Sampling | Langfuse: **100%** of model-call traces (agent runs and pipeline stages). Plain API request spans are **not** sent to Langfuse. Sentry: unchanged. | LLM work is low-volume and high-value; HTTP noise doesn't belong in Langfuse | Ratio-sampling LLM work (loses the runs that need explaining) |
| D8 | Run-quality scores | Computed in `core` from the run outcome; pushed to Langfuse's scores API **after commit**, best effort | Turns stored per-run data into filterable, chartable signals | LLM-judged online scores (an Evaluation-phase concern) |
| D9 | Failure isolation | `BatchSpanProcessor` with a bounded queue (drop when full), a 5 s export timeout, export in a background thread; failures counted, logged and alerted | Never blocks a run (G7) | A synchronous exporter |

## 4. Architecture

```
 ┌──────────── api / worker / agent-worker / outbox-relay processes ────────────┐
 │  tracing.span(...) / tracing.content(...)          (OTel API only)           │
 │        │                                                                     │
 │  TracerProvider ── _FdiSampler                                               │
 │        ├── Sentry span processor ──► Sentry   (content attributes scrubbed)  │
 │        └── LangfuseSpanProcessor (NEW)                                       │
 │               filter: LLM-relevant spans only                                │
 │               map: fdi.* → langfuse.* / gen_ai.*                             │
 │               BatchSpanProcessor ─► OTLPSpanExporter (HTTP, Basic auth)      │
 └──────────────────────────────────────────────┬───────────────────────────────┘
                                                ▼
        ┌──────────── separate compose project `fdi-obs` (network fdi-obs-net) ────────────┐
        │  langfuse-web (/api/public/otel, UI on 127.0.0.1:9516) ─► langfuse-worker         │
        │  ├── obs-postgres    ├── obs-clickhouse    ├── obs-redis    └── obs-minio          │
        └────────────────────────────────────────────────────────────────────────────────────┘

 llm_usage_event (ledger, Postgres) ── trace_id/span_id ──► the same trace in Langfuse
```

### 4.1 Trace and observation model

One Langfuse **trace** per root operation:

| Root | Trace name | `session.id` | `user.id` | Tags |
|---|---|---|---|---|
| Agent run (supervisor) | `agent.supervisor` | `conversation_id`, else `research_session_id`, else `run_id` | Invitee id | `graph:supervisor`, `intent:<lookup…>`, `env:<FDI_ENV>` |
| Agent run (`ask` graph, report graph) | `agent.<graph>` | as above | Invitee id | |
| Pipeline stage (semantic, fog_mapping) | `stage.<name>` | `doc_id` | — | `stage:<name>` |
| Extraction run (S3) | `extraction.run` | `extraction_run_id` | Invitee id | |
| Eval judge | `eval.judge` | eval run id | eval Invitee | `eval` |

Observations under an agent run. `langfuse.observation.type` is set by the mapper; the existing span names are unchanged:

```
agent.run                         type=agent      name=supervisor
├─ agent.node: understand         type=chain
│   └─ model.call                 type=generation name=understand        prompt understand v1
├─ agent.node: scope              type=chain
├─ agent.node: plan               type=chain
│   └─ model.call                 type=generation name=plan              prompt plan v2
├─ agent.node: research           type=chain
│   └─ agent.specialist           type=agent      name=research:t1  (think|act)
│       ├─ model.call             type=generation name=research.turn     prompt research v2
│       └─ agent.tool             type=tool       name=search_company_documents
│           └─ service.retrieval  type=retriever
│               └─ milvus.search  type=span
├─ agent.node: verify             type=chain
│   ├─ verify.figures             type=evaluator  (NEW span; deterministic checks)
│   └─ model.call                 type=generation name=verify.qualitative
├─ agent.node: synthesize         type=chain
│   ├─ model.call                 type=generation name=synthesize
│   └─ answer.policy              type=guardrail  (NEW span)
├─ agent.node: record             type=chain
└─ agent.node: report             type=chain
    └─ model.call                 type=generation name=report.write
```

SQL, MinIO and HTTP auto-instrumented spans are **dropped** by the Langfuse filter. They still go to Sentry. `milvus.search` and `service.retrieval` are kept, because retrieval is context.

## 5. Detailed design

### 5.1 `CallMeta`: one description of every model call

New pure module `backend/src/fdi/core/llm_call.py`. `core` may not import OTel; this module has no I/O.

```python
class Operation(StrEnum):
    UNDERSTAND = "understand"; PLAN = "plan"; RESEARCH_TURN = "research.turn"
    EXTRACTION_TURN = "extraction.turn"; ANALYTICS_TURN = "analytics.turn"
    COMPARISON_TURN = "comparison.turn"; VERIFY_QUALITATIVE = "verify.qualitative"
    SYNTHESIZE = "synthesize"; REPORT_WRITE = "report.write"; ASK_TURN = "ask.turn"
    SEMANTIC_CLASSIFY = "semantic.classify"; FOG_MAPPING = "fog.mapping"
    EXTRACT_FIELD = "extract.field"; EVAL_JUDGE = "eval.judge"

@dataclass(frozen=True)
class CallMeta:
    operation: Operation
    prompt_name: str
    prompt_version: int          # 0 = unversioned (pre-Phase-2), see prompt_hash
    prompt_hash: str             # sha256(template text)[:12]
    agent: str | None = None     # supervisor | research | verification | ...
    task_id: str | None = None   # agent_task.id
    step: int | None = None      # the supervisor step / specialist iteration
    attempt_of: str | None = None  # "repair" for _ask_json's JSON-repair retry

def prompt_hash(template: str) -> str: ...
```

`Prompt` (in `fdi/pipeline/agent_prompts.py`) gets a `hash` property and a `meta(operation, **ids) -> CallMeta` helper. `_SYSTEM_PROMPT` in `platform/semantic.py` and the extraction and FOG-mapping prompts are wrapped in `Prompt(name, 0, text)`, so they get hashes too.

**Protocol change.** The `meta: CallMeta` keyword parameter is **required** on:
- `AgentClient.complete(messages, tools, *, meta)`
- the extractor client's call method
- the semantic client's call method

It is threaded through `ModelCallPolicy.call(fn, *, meta, ...)`.

Call sites to update (complete list):

| File | Calls |
|---|---|
| `pipeline/supervisor.py` | `_ask_json` (understand, plan, verify; the repair attempt has `attempt_of="repair"`), `_think` (`<specialist>.turn`, `task_id`, `step=iteration`), `_synthesize` |
| `pipeline/research_reports.py` | report writer (`report.write`) |
| `pipeline/ask.py`, `pipeline/agent_graphs.py` | `ask.turn` |
| `pipeline/extractor.py` / `platform/extractor.py` | `extract.field` |
| `platform/semantic.py` | `semantic.classify` |
| FOG mapping client call | `fog.mapping` |
| `scripts/eval_answers.py` (`AzureJudge`) | `eval.judge` |
| `pipeline/agent.py` `FakeAgentClient`, the test `RoleAgent` | record `meta`; raise if it is missing |

### 5.2 The `model.call` span becomes a full generation

`ModelCallPolicy.call` already opens `model.call`. It now sets these attributes, all added to `SPAN_KEYS`:

| Attribute | Source |
|---|---|
| `gen_ai.operation.name` | `"chat"` |
| `gen_ai.system` | `azure_openai` (existing) |
| `gen_ai.request.model` | deployment name (existing) |
| `gen_ai.response.model` | **`resp.model`**, the actual model build Azure served |
| `gen_ai.response.id` | `resp.id` |
| `gen_ai.response.finish_reasons` | `[choice.finish_reason]` |
| `gen_ai.request.temperature` | 0 |
| `gen_ai.usage.input_tokens` / `output_tokens` | existing |
| `fdi.operation`, `fdi.prompt.name`, `fdi.prompt.version`, `fdi.prompt.hash`, `fdi.agent`, `fdi.step` | from `CallMeta` (`task_id` is already bound) |
| `fdi.llm.tools_offered` | the number of tool schemas sent (**0 means the model could not call a tool**) |
| `fdi.llm.tool_choice` | `auto` / `required` / `none` |
| `fdi.llm.tool_calls` | the number of tool calls returned |
| `fdi.llm.reply_kind` | `tool_calls` \| `content` \| `empty` |
| `fdi.llm.json_ok` | set by the *caller* when it parses a JSON reply: `True`/`False` (the silent-drop detector) |
| `fdi.model.attempts`, `fdi.model.retry_reason`, `fdi.model.timeout_s` | existing |
| `fdi.status` / `fdi.error_kind` | `ok` / `rate_limited`, `timeout`, `retry_budget_exhausted`, `bad_request`, … |
| `fdi.azure.system_fingerprint` | `resp.system_fingerprint` when present |

**Content** goes through `tracing.content()`, and only when `FDI_LLM_TRACE_CONTENT` is on:
- `fdi.content.prompt`: the messages array as JSON, including tool results as the model saw them (fenced and truncated)
- `fdi.content.answer`: `content`, or the tool calls as JSON

The cap is `FDI_LLM_TRACE_CONTENT_MAX_CHARS` (default 200,000; the old 4,000-character cap stays for Sentry-era debug). When cut, a `[TRUNCATED n chars]` marker is appended.

The `fdi.llm.json_ok` attribute is set on the *current* span right after parsing. `_ask_json`, `_think` and the report writer call `tracing.set_current({...})`, a new helper that sets allow-listed keys on the active span.

### 5.3 Context provenance (G4)

| Span | New attributes (identifiers only, so allowed in Sentry too) |
|---|---|
| `agent.tool` | `fdi.evidence_ids` (the first 50, as a list of strings), `fdi.doc_ids` (distinct), `fdi.result_chars` (size of the copy the model saw), `fdi.result_truncated` (bool), `fdi.outside_scope` (bool), `fdi.approval` (`none`/`pending`/`approved`/`rejected`) |
| `service.retrieval` | `fdi.retrieval.path` (`hybrid`/`vector`/`bm25`/`structural`), `fdi.k`, `fdi.hits`, `fdi.top_pages` (`doc_key:page` × 10), `fdi.degraded` |
| `agent.specialist` (think) | `fdi.context.rounds` (tool rounds replayed), `fdi.context.chars` (assembled prompt size), `fdi.context.memory_claims` (number of `already_verified` claims) |
| `agent.node: context` | `fdi.memory.messages`, `fdi.memory.claims`, `fdi.memory.session_claims`, `fdi.question.merged` (this turn was merged with earlier ones, #139) |
| `agent.node: scope` | `fdi.scope.companies`, `fdi.scope.reports`, `fdi.scope.restricted` |
| `verify.figures` (NEW) | `fdi.claims.checked`, `fdi.claims.verified`, per-status counts, and `fdi.claims.failed_checks` (check names, e.g. `["value","basis"]`) |
| `answer.policy` (NEW) | `fdi.policy.replaced` (bool), `fdi.policy.offending` (count), `fdi.answer.kind` |

`fdi.evidence_ids` and `fdi.top_pages` are lists of identifiers. `_clean()` is extended to accept bounded lists of short strings: at most 50 items, each at most 128 characters.

### 5.4 Langfuse span processor and mapper

New module `backend/src/fdi/platform/obs/langfuse.py`. It is **only** wired up by `tracing.configure_tracing`.

```python
class LangfuseSpanProcessor(SpanProcessor):
    """Filters and maps FDI spans for Langfuse, then batches them to OTLP."""
    def __init__(self, exporter: SpanExporter, *, content: bool, max_queue: int = 4096): ...
    def on_end(self, span: ReadableSpan) -> None:
        if not _is_llm_relevant(span): return          # drop SQL/HTTP/MinIO
        self._batch.on_end(_LangfuseView(span, content=self._content))
```

- **Filter** (`_is_llm_relevant`): span name in {`agent.run`, `agent.node`, `agent.specialist`, `agent.tool`, `model.call`, `service.retrieval`, `milvus.search`, `verify.figures`, `answer.policy`, `stage.run`, `extraction.run`, `eval.judge`}. The parent chain is preserved, because dropped spans are leaves (SQL, HTTP, MinIO).
- **Mapping** (`_LangfuseView`) is a read-only wrapper that adds Langfuse's OTel properties computed from FDI attributes:

| Langfuse property | From |
|---|---|
| `langfuse.trace.name`, `langfuse.session.id`, `langfuse.user.id`, `langfuse.trace.tags`, `langfuse.environment`, `langfuse.release` (git sha) | root span attributes, `FDI_ENV`, build sha |
| `langfuse.observation.type` | span name → `agent`/`chain`/`generation`/`tool`/`retriever`/`evaluator`/`guardrail`/`span` |
| `langfuse.observation.input` / `.output` | `fdi.content.prompt` / `fdi.content.answer` (generation), or tool arguments / result preview (tool) |
| `langfuse.observation.model.name` | `gen_ai.response.model`, falling back to `gen_ai.request.model` |
| `langfuse.observation.model.parameters` | `{"temperature":0,"tool_choice":…}` |
| `langfuse.observation.usage_details` | `{"input": …, "output": …}` |
| `langfuse.observation.prompt.name` / `.version` | `fdi.prompt.name` / `fdi.prompt.version` |
| `langfuse.observation.level` | `ERROR` when `fdi.status != ok`, `WARNING` when `fdi.llm.json_ok == False`, `fdi.result_truncated` or `fdi.policy.replaced` |
| `langfuse.observation.metadata.*` | the remaining `fdi.*` keys |

- **Cost.** Langfuse computes it from a model-price definition for `gpt-4.1` that matches `FDI_GPT_*_USD_PER_MTOK`. A setup script (§8) upserts it, so Langfuse and the ledger use the same prices. The INR ledger remains the billing source of truth.
- **Exporter.** `OTLPSpanExporter(endpoint=f"{FDI_LANGFUSE_HOST}/api/public/otel/v1/traces", headers={"Authorization": "Basic " + b64(pk:sk)}, timeout=5)`. Dependency to add: `opentelemetry-exporter-otlp-proto-http`.
- **Isolation (D9).** `BatchSpanProcessor(max_queue_size=4096, schedule_delay_millis=2000, export_timeout_millis=5000)`. Spans that don't fit are dropped and counted. A wrapper exporter counts consecutive export failures and logs `langfuse.export_failed` (rate-limited to one per minute).

> **Verify during implementation:** the `langfuse.*` attribute names and the observation types above follow Langfuse v3's OTel property mapping. Pin the Langfuse image version, check every mapped key against that version's docs, and lock it with the mapper's unit test.

### 5.5 Sentry stays content-free

The Sentry processor would see `fdi.content.*` on the same span object. `init_sentry` therefore adds a `before_send_transaction` hook that deletes every key in `CONTENT_KEYS` and every `langfuse.observation.input/output` key from each span's `data`. A unit test feeds a transaction containing content keys through the hook and asserts that none survive. This is the guard for D3.

### 5.6 Trace roots outside the agent runtime

| Workflow | Where | Root span + bind |
|---|---|---|
| Pipeline stage (semantic, fog_mapping) | `pipeline/run.py` / stage runner | `stage.run {fdi.stage, fdi.doc_id}`; bind `correlation_id`, plus `doc_id` and `stage_run_id` (two new context keys) |
| Extraction run (S3 / #87) | `pipeline/extraction_runs.py` executor | `extraction.run {fdi.extraction_run_id, fdi.draft}`; bind `user_id`, `company_id` |
| Eval judge | `scripts/eval_answers.py` | `eval.judge {fdi.eval_item}` |

New context keys: `doc_id → fdi.doc_id`, `stage_run_id → fdi.stage_run_id`, `extraction_run_id → fdi.extraction_run_id`, `conversation_id → fdi.conversation_id`, `research_session_id → fdi.research_session_id`. The runtime binds `conversation_id` and `research_session_id` in `AgentRunService.execute` (they are on `agent_run`), so the mapper can derive `session.id`.

### 5.7 Usage ledger: migration `0033_llm_usage_observability`

`llm_usage_event` changes. All new columns are nullable, so old rows stay valid.

| Column | Type | Note |
|---|---|---|
| `operation` | `varchar(32)` | `CallMeta.operation` |
| `prompt_name` | `varchar(64)` | |
| `prompt_version` | `int` | |
| `prompt_hash` | `varchar(12)` | |
| `agent_task_id` | `varchar(36)` FK `agent_task.id` ON DELETE SET NULL | |
| `step` | `int` | |
| `deployment` | `varchar(64)` | `gen_ai.request.model` |
| `model_version` | `varchar(64)` | `resp.model` |
| `finish_reason` | `varchar(24)` | |
| `tool_calls` | `int` | the number returned |
| `status` | `varchar(16)` NOT NULL DEFAULT `'ok'` | `ok` \| `failed` |
| `error_kind` | `varchar(32)` | from `ModelCallFailed.reason`, or the exception class |
| `trace_id` | `varchar(32)` | hex, from the active span |
| `span_id` | `varchar(16)` | |

- Index `ix_llm_usage_event_trace` on `(trace_id)`, and `(agent_run_id, operation)`.
- **Failed calls.** `ModelCallPolicy.call` raises `ModelCallFailed` after its last attempt. Each client catches it, and the caller's recorder writes a row with `status='failed'`, `error_kind`, `attempts`, `input_tokens=0` and `output_tokens=0` (Azure does not bill failed requests), then re-raises. For agent runs, `RunContext.record_model_step` gets a `record_failed_call(meta, error)` sibling. For pipeline sites, `_record_llm_usage` gets the same.
- `record_llm_usage(...)` gains the new keyword arguments. **Every** caller passes `meta` and the response fields; a repository unit test fails if `operation` is None for an agent-source row.

**Two SQL views** (same migration) for operators, with prices applied at read time:
- `v_llm_calls`: the ledger joined to `agent_run` (status, graph) and `agent_task` (specialist)
- `v_llm_operation_daily`: calls, failures, tokens, p50/p95 `duration_ms`, attempts > 1 rate, grouped by day × operation × prompt_version × model_version

The INR column is added in `spend_report` code, not in the view, keeping the read-time pricing rule.

### 5.8 Run-quality scores (D8)

New pure function `fdi.core.run_quality.scores(result, tasks, invocations) -> list[Score]` (name, value, data_type):

| Score | Type | Definition |
|---|---|---|
| `verified_ratio` | numeric 0–1 | verified claims / all claims (null when there are no claims) |
| `claims_total` | numeric | |
| `policy_replaced` | boolean | the answer policy replaced the model's prose |
| `zero_tool_tasks` | numeric | specialist tasks that finished with 0 tool calls |
| `json_dropped` | numeric | specialist turns whose findings reply did not parse (from §5.2) |
| `budget_truncated` | boolean | a task hit `max_tool_calls` or its iteration cap, **even when the run reports `completed`** |
| `stop_reason` | categorical | the run's stop reason, or `none` |
| `outcome_kind` | categorical | `answer` / `clarification` / `refusal` |
| `tool_failures` | numeric | invocations with status not `completed` |

- **Pushed** from `AgentRunService._finish_done` *after* commit with `POST /api/public/scores` (`traceId` = the run's trace id hex), through a small `platform/obs/langfuse_api.py` (httpx, 3 s timeout, no retries, failures logged).
- **Stored** on `agent_run.result["quality"]` too, so SQL and the eval harness can use the scores without Langfuse.
- `budget_truncated` needs `_think` to record when a task was forced to finish. Add `"truncated": true` to the task state and the `task.completed` event payload. This also gives the Activity block the information it needs to say so.

### 5.9 Settings

All new settings are **optional, with defaults**. Per the `pymilvus` `load_dotenv` trap, a new *required* `FDI_` setting breaks every stub `Settings` site.

| Setting | Default | Meaning |
|---|---|---|
| `FDI_LANGFUSE_HOST` | `None` | e.g. `http://langfuse-web:3000`; None means the Langfuse processor is off |
| `FDI_LANGFUSE_PUBLIC_KEY` / `FDI_LANGFUSE_SECRET_KEY` | `None` | project keys |
| `FDI_LLM_TRACE_CONTENT` | `true` | content to Langfuse (never to Sentry) |
| `FDI_LLM_TRACE_CONTENT_MAX_CHARS` | `200000` | per attribute |
| `FDI_ENV` | `local` | `langfuse.environment`: `local` or `prod` (the only two environments). Eval-harness runs are told apart by the `eval` tag and the eval Invitee, not by environment. |
| `FDI_RELEASE` | git sha at build | `langfuse.release` |

`setup_process_tracing` turns tracing on when **either** Sentry or Langfuse is configured. Today it requires Sentry.

## 6. ADR-0024 (written with slice O2)

> **LLM traces with content go to a self-hosted Langfuse; Sentry stays content-free.**
>
> Context: ADR-0015 kept all content out of traces because Sentry is the export. Explaining model behaviour needs prompts and replies (spec 2026-12-02).
>
> Decision: (1) OpenTelemetry remains the only instrumentation API, configured only in `fdi.platform.obs.tracing`. (2) A Langfuse span processor exports LLM-relevant spans over OTLP to a self-hosted Langfuse inside FDI's deployment, with content on by default. (3) Content never reaches Sentry: a `before_send_transaction` scrubber removes it, and a test enforces this. (4) A new span attribute still needs allow-listing in `SPAN_KEYS`, and identifier lists are bounded.
>
> Consequences: Langfuse holds Invitee questions and Report text, so it is treated like the application database: self-hosted only, as a separate compose stack (`fdi-obs`) with its own stores, the same 180-day retention as agent activity, and an admin-only UI bound to localhost or an admin allow-list. Moving it to a managed or third-party host requires re-deciding D3.

## 7. Deployment

### 7.1 A separate observability stack

The observability stack is its **own compose project**, separate from the application stack. It runs on the same machine for now (the developer laptop), and can move to its own host later without changing application code: only `FDI_LANGFUSE_HOST` changes.

- **Files:** `observability/compose.yml` and `observability/.env.example` at the repo root, outside `docker/`, so neither stack's `-f` list can pull in the other.
- **Project name:** `fdi-obs` (`docker compose -p fdi-obs -f observability/compose.yml up -d`).
- **No shared state with the app.** It does **not** reuse the application's Postgres, Redis or MinIO. It has its own, so that:
  - restarting, upgrading or wiping either stack never touches the other
  - the app's data volumes hold no observability data
  - moving the stack to another host is a copy of one directory plus its volumes
- **Networking.** The Docker network `fdi-obs-net` is created by the `fdi-obs` stack itself, so it exists exactly while that stack does. `langfuse-web` joins it. The application stack's `api`, `worker`, `agent-worker` and `outbox-relay` join it through the committed overlay `docker/compose.obs.yml`, passed as an extra `-f` (`docker/compose.override.yml` is git-ignored, so it cannot carry this). *(Amended in O3.)* The app then exports to `http://langfuse-web:3000` by service name. If the network doesn't exist (the obs stack was never started), the app runs exactly as before: export is off when `FDI_LANGFUSE_HOST` is unset (§5.9).

| Service (`fdi-obs`) | Image (pin exact versions) | Notes |
|---|---|---|
| `langfuse-web` | `langfuse/langfuse:4.91.0` | UI and OTLP ingest; host port **127.0.0.1:9516** only (classic ports are taken by Atlas) |
| `langfuse-worker` | `langfuse/langfuse-worker:4.91.0` | async ingestion |
| `obs-postgres` | `postgres:17` | Langfuse metadata; volume `obs_postgres_data` |
| `obs-clickhouse` | `clickhouse/clickhouse-server:26.3.62.3` | trace storage; volume `obs_clickhouse_data`; memory limit 2 GB |
| `obs-redis` | `redis:7` | queue and cache |
| `obs-minio` | `minio/minio` | event blobs and media; volume `obs_miniodata`; internal only |

**Version (amended in O3, 2026-12-02).** The stack runs **Langfuse v4**, not v3. v4 is the maintained line, and the user chose it when the image was pinned. v4 consequences, checked against a live 4.91.0:
- the trace-wide properties (trace name, user, session, tags, environment, release) must be on *every* span;
- exports send `x-langfuse-ingestion-version: 4`, or ingestion can lag by up to 10 minutes;
- the v1 trace and observation APIs are disabled (`events_only`), so `purge-langfuse` lists old traces through `GET /api/public/v2/observations?toStartTime=` with cursor paging and deletes them with `DELETE /api/public/traces`;
- `langfuse-web` needs `HOSTNAME=0.0.0.0`. On two networks, Next.js otherwise binds to only one interface.

**Resource budget.** About 3.5–4 GB in total, which is expected to be ClickHouse plus the two Langfuse services plus the small stores; measure it on first start. On a laptop that also runs the app stack, start `fdi-obs` only when you're investigating, or keep it running. Nothing in the app depends on it.

**Secrets** (`NEXTAUTH_SECRET`, `SALT`, `ENCRYPTION_KEY`, the Postgres, ClickHouse and MinIO passwords, the Langfuse project keys) live in `observability/.env`. That file is git-ignored, like the app's credentials, and never committed. The app reads only `FDI_LANGFUSE_PUBLIC_KEY` and `FDI_LANGFUSE_SECRET_KEY`, from its own `.env`.

### 7.2 Access: admin only

- `AUTH_DISABLE_SIGNUP=true`: no self-registration. The single admin account is created on first start through Langfuse's headless initialisation (`LANGFUSE_INIT_ORG_*`, `LANGFUSE_INIT_PROJECT_*`, `LANGFUSE_INIT_USER_*` in `observability/.env`), and the project keys are created with it.
- **One organisation and one project** (`fdi`), with the admin as owner. No other members are invited.
- The UI port is bound to `127.0.0.1` only: reachable from the laptop, not from the LAN. On a hosted `prod`, it sits behind the same reverse proxy and IP allow-list as other admin tools, never on a public route.
- Langfuse accounts are separate from FDI accounts. An FDI admin does not automatically get a Langfuse login, and the Langfuse admin has no FDI rights.

### 7.3 Setup and retention

`fdi-agent setup-langfuse` is a new CLI command and is idempotent. It:
1. checks connectivity
2. upserts the `gpt-4.1` model price from `FDI_GPT_*` settings
3. creates the score configs (§5.8)
4. prints the project's trace URL template

**Retention target:** 180 days, matching `FDI_AGENT_ACTIVITY_RETENTION_DAYS`. If the pinned Langfuse version's data-retention setting is not available in the self-hosted open-source edition, `fdi-agent purge-langfuse` deletes traces older than that through the public API on the same schedule as `purge-activity`. Check this when pinning the version.

**Backups:** none locally (losing traces on a laptop is acceptable). On a hosted `prod`, back up the `obs_*` volumes like the app's.

### 7.4 Application-level observability (traces, logs, metrics): companion spec

This spec covers **LLM** observability only. General application observability (full application traces including SQL, HTTP and MinIO; aggregated logs; request, queue and container metrics) is a **separate companion spec**. That spec is expected to add a `grafana/otel-lgtm` container (Grafana + Tempo + Loki + Prometheus, OTLP in) to the same `fdi-obs` stack, fed by the existing `tracing.py` configuration. Nothing here blocks that or depends on it.

**Sentry:** setting `FDI_SENTRY_DSN` remains an option for error grouping and alert delivery. Without it, the `check_alerts` warnings appear only in the logs, and `fdi-agent health` exit codes remain the signal.

## 8. Alerts and dashboards

New `check_alerts` conditions in `pipeline/agent_ops.py`. They query the ledger and runs, so they work without Langfuse.

| Alert | Fires when (window `FDI_ALERT_ERROR_WINDOW_MINUTES`) |
|---|---|
| `llm_failure_rate` | `status='failed'` rows / all rows ≥ threshold (default 10%, at least 20 calls) |
| `llm_retry_rate` | rows with `attempts > 1` / all rows ≥ threshold (default 25%) |
| `zero_tool_research` | finished supervisor runs whose research tasks made 0 tool calls / finished runs ≥ threshold (default 20%, at least 5 runs). This is the "0 tasks" detector. |
| `policy_replaced_rate` | runs with `policy_replaced` / answered runs ≥ threshold (default 30%) |
| `langfuse_export_failing` | export failures in the process counter over the last N minutes (reported by `fdi-agent health`) |

Saved Langfuse dashboards (documented in `docs/operations/llm-observability.md`, created by hand):
1. **Operations.** Calls, p50/p95 latency and tokens by operation and prompt version; error and retry rates; cost per day.
2. **Agent quality.** The scores from §5.8 over time; traces filtered by `budget_truncated`, `zero_tool_tasks > 0` or `json_dropped > 0`.
3. **Prompt version comparison.** The same operation across prompt versions or hashes: tokens, latency, JSON-parse failure rate. This is the Phase 2 starting point.

## 9. Implementation slices

Each slice is one PR and is independently useful.

| Slice | Scope | Needs infra? |
|---|---|---|
| **O1: Call metadata and ledger** | `core/llm_call.py`, prompt hashes, `meta` threaded through all clients and call sites (§5.1); migration 0033; failed-call rows; SQL views; new `check_alerts` conditions | no |
| **O2: Generation and provenance spans** | the `model.call` attributes from §5.2, provenance attributes from §5.3, the new `verify.figures` and `answer.policy` spans, new context keys, the `tracing.set_current` helper, the Sentry scrubber; ADR-0024 | no (testable with the in-memory exporter) |
| **O3: Langfuse sink** | `platform/obs/langfuse.py` (processor, mapper, exporter, failure counter), settings, the separate `observability/` stack with admin-only init (§7), the `fdi-obs-net` hookup in `docker/compose.override.yml`, `fdi-agent setup-langfuse`, the ops doc | yes (Docker) |
| **O4: Non-agent roots** | `stage.run`, `extraction.run`, `eval.judge` roots and binds (§5.6) | no |
| **O5: Run-quality scores** | `core/run_quality.py`, the truncated flag in `_think` and in events, `result["quality"]`, score push | O3 for the push only |

Recommended order: **O1 → O2 → O3 → O5 → O4**. O1 and O2 already answer most questions from SQL and logs, and Sentry once its DSN is set, before any new container exists.

## 10. Testing

| Test | Level | Asserts |
|---|---|---|
| `test_call_meta_required` | unit | `FakeAgentClient` and `RoleAgent` raise without `meta`; every supervisor model call in a scripted run carries the expected operation, prompt and version |
| `test_prompt_hash_stable` | unit | the hash changes exactly when the template text changes |
| `test_generation_span_attributes` | integration (in-memory exporter) | a scripted research run produces `model.call` spans with operation, prompt, `tools_offered`, `reply_kind`, `json_ok` and the response model |
| `test_tool_span_provenance` | integration | `agent.tool` carries evidence ids and doc ids; the list is capped at 50 |
| `test_sentry_scrubber_removes_content` | unit | no `fdi.content.*` or `langfuse.observation.input/output` key survives `before_send_transaction` |
| `test_content_off_means_no_content` | unit | with `FDI_LLM_TRACE_CONTENT=false`, no content attributes are set |
| `test_langfuse_mapper` | unit | the mapper produces the expected `langfuse.*` keys and observation types for each span kind; SQL and HTTP spans are filtered out; the parent chain is intact |
| `test_langfuse_down_run_completes` | integration | the exporter points at a closed port, the run completes, and the drop counter increments |
| `test_failed_call_ledger_row` | integration | a `ModelCallFailed` writes a `status='failed'` row with `error_kind` and `attempts`, and the run fails as before |
| `test_ledger_trace_join` | integration | ledger rows of a run carry the run trace's `trace_id` |
| `test_run_quality_scores` | unit | each score from §5.8 for hand-built outcomes, including `budget_truncated` on a `completed` run |
| `test_zero_tool_alert` | integration | seeded runs with zero-tool research tasks trigger `zero_tool_research` |
| Failure-matrix row `langfuse_down` | release check | Langfuse stopped mid-run: the run completes; no latency added beyond 5 s per export batch |
| `lint-imports` | CI | `core` still imports no `opentelemetry`, `sentry_sdk` or `langfuse` (`core-no-observability` contract) |

## 11. Deferred (with the reason)

- **Time to first token.** Needs `stream=True` in the three clients and token accounting from the stream. Worth doing when answers are streamed from the model; today they are streamed only after the answer policy passes them (ADR-0019).
- **Prompt registry, prompt-version promotion, Langfuse prompt management.** Phase 2. Phase 1's `prompt_hash` and `langfuse.observation.prompt.*` linkage are the bridge.
- **Online LLM-judge scores** on sampled production traces. That belongs to the Evaluation phase; the offline judge stays where it is.
- **Pushing eval-harness results into Langfuse** as datasets and experiments. That belongs to the Evaluation phase; this phase's `trace_id` on ledger rows already lets `eval_answers.py` link items to traces.

## 12. Decisions taken (2026-12-02)

1. **Where Langfuse runs:** as its own compose stack (`fdi-obs`), separate from the application, on the same laptop for now (§7.1). It moves to its own host later with only `FDI_LANGFUSE_HOST` changing.
2. **Who can access the Langfuse UI:** admin only. Signup is disabled, there is one project, and the UI is bound to localhost (§7.2).
3. **Environments:** only `local` and `prod`; there is no UAT. Content capture is on in both (D3). Revisit before a public `prod` if hosting changes the trust boundary, for example a managed or remote observability host.

## 13. Remaining open questions

1. Whether to write the companion **platform observability** spec (§7.4: Grafana LGTM for application traces, logs and metrics) now or after O1–O3.
2. Whether content capture in a hosted `prod` needs a per-Invitee opt-out, or whether admin-only access is enough. The default assumed here is that admin-only access is enough.

## 14. Acceptance criteria

1. One research question in the Research tab produces **one Langfuse trace**. It is grouped under the Conversation's session and the Invitee's user, and contains nested agent, chain, generation, tool and retriever observations matching §4.1.
2. Every generation shows the operation, prompt name, version and hash, deployment and model build, temperature and tool choice, tool counts, input and output tokens, latency, attempts, the messages that were sent and the reply.
3. Every tool observation lists the Evidence ids and Reports it returned.
4. The trace carries the scores from §5.8. A run whose research task made zero tool calls shows `zero_tool_tasks ≥ 1`.
5. `SELECT … FROM v_llm_operation_daily` breaks a day's spend and latency down by operation and prompt version. A failed model call appears as a `failed` row.
6. With Langfuse stopped, runs complete normally, and `fdi-agent health` reports `langfuse_export_failing`.
7. No Sentry event contains prompt, answer, tool-argument or Report text (scrubber test, plus a manual check of one Sentry transaction).
