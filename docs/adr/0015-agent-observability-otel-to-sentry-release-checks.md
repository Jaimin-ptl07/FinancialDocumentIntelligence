---
status: accepted
---

# Agent observability is OpenTelemetry exported to Sentry; the evaluation and failure suites are release checks, not CI gates

S10 (#39) needs one trace that explains a slow or failed investigation across every hop (API → Agent run → graph node → specialist → tool → service → Postgres / Milvus / MinIO → model call), with the design's correlation attributes and no Report content (design §13.5). It also needs the failure matrix, the tool-security suite, the injection corpus and S1 run before deploys. This decides how (design ADR-012).

## Decisions

- **Tracing is OpenTelemetry, exported by the Sentry already deployed.** `fdi.platform.obs.tracing` is the only module that configures it. It is on only when `FDI_SENTRY_DSN` is set: Sentry is the export, so with Sentry off there is nowhere for spans to go.
  - **Instrumentation.** FastAPI, Celery, asyncpg (under SQLAlchemy), psycopg (the checkpointer) and httpx (Azure OpenAI) are instrumented automatically. Manual spans cover the Agent run, each graph node, each specialist turn, each tool call, the retrieval service, Milvus, MinIO and each model call (with the model-call policy's attempts).
  - **No collector service.** Sentry's span processor exports, with `instrumenter="otel"`.
- **Correlation attributes are bound, not passed.** `tracing.bind(run_id=…, task_id=…, company_id=…, user_id=…, correlation_id=…)` stamps every span started under it, auto-instrumented ones included, and binds the same ids into structlog, so every log line carries them. Workspace is not an attribute: it is not a boundary.
- **One trace from request to run, however the run is published.** At submit, the request's W3C traceparent is stored on the run (`agent_run.trace_parent`, migration 0026). The worker's `agent.run` span continues that trace, whether the API's fast path or the outbox relay published the message.
- **Sampling.** Agent-run work is always sampled, even under a request that fell outside the ratio. Plain API requests are sampled at `FDI_TRACE_SAMPLE_RATIO` (0.1).
- **No content by default.** (Superseded in part by ADR-0024: content now goes to a self-hosted Langfuse, and Sentry's scrubber removes it.) Span attributes are an allow-list of identifiers, names, counts and timings; anything else raises. Prompts, answers, tool arguments and Report text are added only through `tracing.content()`, a no-op unless `FDI_TRACE_CONTENT` is on (debug only). A span's error records the exception type, not its message, which can quote content. SQL spans carry statement text, never parameters.
- **Release checks, not CI gates.** These are required before a deploy that touches the agent system, with results attached to the release (docs/operations/release-checklist.md):
  - the failure matrix (`scripts/failure_matrix.py run`; needs Docker, takes minutes);
  - S1 against the last baseline, and the `adversarial` benchmark (both live Azure, with a cost);
  - the load test (live).

  The tool-security suite and the offline injection and isolation tests are cheap and deterministic, so they run in the normal unit and integration suites.

## Considered Options

- **OpenTelemetry to Sentry** (chosen): one vendor-neutral API, no new service.
- **Sentry's own tracing SDK.** It has no psycopg or asyncpg integration of the same depth, and it ties every span call to the vendor.
- **An OTLP collector plus Tempo or Jaeger.** It is a new stateful service on a 16 GB box for a Gated demo's traffic.
- **Making S1 or the failure matrix a CI gate.** S1 costs about INR 630 a run and depends on Azure latency; the matrix needs containers and minutes. Both would be flaky gates that get skipped.

## Consequences

- With Sentry off, tracing costs nothing. With it on, every Agent run is a Sentry transaction, so the Sentry event quota must be sized for the run volume.
- A new span attribute must be allow-listed in `tracing.SPAN_KEYS`. That list is the review point for content leaks.
- `core` may not import `opentelemetry` or `sentry_sdk` (import-linter contract `core-no-observability`).
