"""The `llm_eval` job (registry R4, #120; spec docs/superpowers/specs/
2026-12-02-prompt-model-registry-design.md sec 5.4): run the eval that covers
a draft's operation, for live AND for the draft on the same items, and decide
the strict no-drop verdict (`fdi.modules.llmops.domain.gate.regression`).

    start_eval   the admin's request: validate the draft, resolve what will
                 run (`plan`), estimate its cost, and write the
                 `llm_eval_run` row, its `llm_eval` API job and the job's
                 outbox row in the CALLER's transaction (Audit event too)
    run_eval     the job body: pin both sides, run them, score them, write
                 the verdict, the scores and a Markdown report

Two evals (`fdi.modules.llmops.domain.gate.EVAL_FOR`):

* **S1** -- for each benchmark item of the plan's kinds, TWO supervisor runs
  (the `/ask` graph): one pinned to live (no overrides), one with
  `llm_overrides` naming the draft. Each run has its own child `api_job` of
  kind `llm_eval` -- the only kind whose overrides `AgentRunService` honours
  (spec sec 2) -- whose result is the `/ask` body, read exactly as the S1
  harness reads it (`fdi.modules.evaluation.domain.ask_result`), then `score_run` per side. The
  runs are owned by the admin who started the eval, so their spend counts
  against that admin's daily cap and shows in `fdi-agent costs`; their ledger
  rows carry `eval_`-prefixed sources (`usage.EVAL_SOURCE_PREFIX`). The runs
  are READ-ONLY: every write tool answers "not available in an eval run"
  (`agent_tool_registry.eval_refusal`), and the supervisor records no Research
  session, Findings or report -- an eval compares answers, it never changes
  FDI's data. A child run is submitted with what `/ask` submits
  (`{"question": ...}`), plus the draft's overrides on the draft side, and is
  keyed by (eval, side, item): a redelivered eval reuses it, never pays twice.
  Item by item, both sides together; the job waits by polling `agent_run`
  status every `poll_interval` seconds (5 s) for at most
  `child_timeout_seconds` per item -- the worker sets twice the agent's wall
  clock plus 5 minutes of queueing (35 min at the defaults). A pair not
  finished by then is cancelled and the eval FAILS, so the worker is never
  blocked for longer than items x that timeout.

* **FOG** -- for each ground-truth issuer, the `fog_mapping` stage body runs
  on the Report's `fog_objects` artifact, once on live's pin and once on the
  draft's. `run_stage` is NOT reused: it writes a `stage_run` row under the
  document and pins live itself, and an eval must never touch live keys or
  rows (spec sec 2). The stage body is pure over its context, so it is
  called directly and its output stored under `eval/<eval id>/<side>/...`
  only. Nothing after it runs: no `fog_reason`, no fact projection, no
  graph load or Milvus. Scored with `score_document` against the hand-keyed
  statements, one item per ground-truth value.

The optional LLM judge never gates: it runs only when `include_judge`, on
the pinned `eval_judge` prompt and `eval.judge` model, and its scores are
only shown.

An eval whose live side is degraded (the registry was unreadable, so live
was served from a stale cache or the code) FAILS with "live side degraded"
and no verdict: comparing a draft with a stand-in for live proves nothing.

The job is a package (Task 18), cut along the module's own sections, bodies
verbatim: `common` (names, errors, services, the running eval's state), `start`
(starting an eval), `prepare` (pinning both sides), `s1` and `fog` (the two
evals), `finish` (cost, verdict, failure, report), `run` (the job body) and
`job` (the registered `llm_eval` API job). Nothing is re-exported here.
"""
