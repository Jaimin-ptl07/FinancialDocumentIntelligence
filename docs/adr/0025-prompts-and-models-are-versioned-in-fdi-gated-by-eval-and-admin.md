---
status: accepted
---

# Prompts and models are versioned in FDI, gated by an eval and the admin

Every prompt was a constant in code, and every model call used one Azure deployment (`FDI_GPT_DEPLOYMENT`). Changing either meant a code change, CI and a deploy. That pipeline was slow, but it was also the only safety net. LLMOps Phase 2 (epic #124, slices R1–R7 = #117–#123; spec `docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md`) lets the admin change a prompt's text, or the model a kind of call uses, without a deploy. Taking the deploy away must not take the safety net away. This builds on ADR-0018 (audit events), ADR-0023 (draft dry runs) and ADR-0024 (LLM traces in Langfuse), and on Phase 1's per-call `CallMeta` (operation, prompt name, version and hash).

## Decisions

- **FDI's own registry in Postgres is the source of truth.** It has two independent registries, each versioned and gated on its own:
  - **Prompt versions** (`llm_prompt_version`): one row per prompt name and version, with the text and its hash.
  - **Model configs** (`llm_model_config`): one row per `Operation` and version, with the deployment, the model family, the temperature and the input and output USD prices per million tokens.

  Each name has at most one `live` row and at most one `draft` row (partial unique indexes, migration 0034). Endpoint, key and API version stay in settings, so only deployments in the configured Azure resource can be chosen.
- **Deploying the registry changes nothing.** `fdi-agent seed-registry` (the `migrate` service's last step) makes every in-code prompt `live` at its own number and identical text, v0 included, so names, versions and hashes match what Phase 1 recorded. Every operation gets a v1 model config from `FDI_GPT_DEPLOYMENT`, `FDI_GPT_MODEL` and the `FDI_LLM_*_COST_PER_MTOK_USD` prices. From then on those settings only seed operations the registry does not have yet, and they serve a registry outage.
- **Runs pin their versions; no answer mixes two versions.** Each process caches the live set. The API process LISTENs on `fdi_llm_registry` and hears an approval at once. Workers run `asyncio.run` per task, so they poll every 30 s instead. An Agent run pins just before it is claimed, and the claim stores the pin in `agent_run.versions` (#174: a registry read inside the claim held the run's row locks for as long as it stalled); a resume re-pins those exact versions, checked by hash. A pipeline stage run and an extraction run pin when they start. If the registry cannot be read (or does not answer within 10 s), the process serves its last cached live set for up to 10 × the refresh (about 5 min). After that it falls back to the in-code prompts and the settings model, logged with both hashes. It never falls back to a draft.
- **Approving is the gate.** A draft becomes live only through `approve`, and only an admin may call it.
  - **An operation covered by an eval** (`fdi.core.llm_gate.EVAL_FOR`) needs its draft's latest eval to have **passed**, on evidence that is still fresh. The rule is strict no-drop: per kind, no drop in `accuracy`, `citation_validity` or `completion_rate`, and no item that live got right and the draft got wrong. For `fog.mapping`, no ground-truth value that live matched may be missed. There is no tolerance and no override.
  - **A review-only operation** is approved on the admin's review alone.
  - **Evidence goes stale.** An eval stops counting once live's versions for the operation change, or once the draft is edited.
  - **The LLM judge never gates.** It is optional, and its scores are only shown.
- **Evals run in-process as an `llm_eval` job.** The job runs both sides in the same eval run, on the same items: live, and the draft through overrides. Only an `llm_eval` job's overrides are honoured.
  - **S1** runs the supervisor on the benchmark items of the kinds that exercise the operation.
  - **FOG** runs the `fog_mapping` stage body on the TCS, RIL and REMC ground-truth Reports. It writes artifacts only under `eval/<id>/…` and stops at the stage's own output.
- **Rollback makes a retired version live again without an eval.** It was live before.
- **Approve on `local`, promote to `prod`.** `fdi-agent registry-export` writes the approved versions and their eval evidence to a JSON bundle, and `fdi-agent registry-import` makes them live on prod at the same name, number and hash. Prod does not re-run the eval. With `FDI_ENV=prod`, drafting, evals, approval and discard are refused (409). Rollback, import and the model test call stay allowed.
- **Pricing follows the model config a call used.** That covers the ledger (`cost_usd`, `model_config_version`), the daily spend cap, `fdi-agent costs` and Langfuse (one model definition per live model). Approval refuses a config with no prices.
- **Every change is an Audit event** on its own path, `registry` (migration 0036): a saved draft, a code draft, an eval started and finished, an approval, a discard, a rollback, a promotion and a test call.

## As built (deviations from the spec)

- **More review-only operations.** `report.write` and `ask.turn` are review-only, beside `semantic.classify`, `extract.field` (with `extract_unit`) and `eval.judge`. An S1 eval never reaches them: eval runs write no Research report, and `/ask` runs the supervisor. Every eval also fails unless the draft side's ledger shows a call made with the draft's version (the exercised-draft guard).
- **Evals are bounded.**
  - **Spend.** An eval spends against the starting admin's own daily spend cap. It is refused up front when its estimate is more than what is left of the cap, and it fails if the cap runs out mid-eval.
  - **One at a time.** Only one eval runs at a time, with a 4-hour deadline. An eval past its deadline is reaped as failed.
  - **Read-only.** Every write tool answers "not available in an eval run", and no Research session, Finding or report is recorded.
  - **Live must be real.** An eval whose live side came from a stale cache or the code fallback fails with "live side degraded".
- **At most one draft per name.** A prompt changed in code becomes a "from code" draft on `local`. A screen draft of the same name is discarded (kept, with a note), not held as a second candidate. Prod never creates code drafts: it logs `llm_registry.prod_code_drift`. Unapproved code drafts are listed as an informational line by `fdi-agent health`.
- **Artifact keys follow the pinned row's origin.** The keys for `semantic` and `fog_mapping` gain registry material only when the pinned prompt or model row is not a seed row, so seeded versions keep today's keys byte for byte. An outage fallback is marked off-seed, so it never writes under a seed key.
- **Promotion is a CLI step, not an HTTP route.**
  - **All or nothing.** An import is refused before any write if a version is already on prod with a different hash. The importer never renumbers.
  - **It follows the source's live status, not the last approval.** A version the source rolled back from is imported retired.
  - **It never undoes a rollback on prod.** When the source's live version is already on prod as retired, import leaves prod's live alone and adds a note.
  - **Evidence.** The full eval evidence goes on the imported row (`promotion_evidence`, migration 0038), and a summary goes on the Audit event.
- **The spend cap uses the dearest price.** The allowance a run is given is converted to tokens at the dearest price it could be billed at: the settings price, every live config's price, and the price of every config retired in the last 300 s (10 × the 30 s refresh).
- **Registry events before 0036 stay where they were.** The Audit log is append-only, so `llm_registry.*` events written before migration 0036 stay under the `research` path.
- **Not built:** a read-only mirror of the prompts in Langfuse, and deployments in a second Azure resource.

## Considered options

- **A: FDI's own registry** (chosen). The editing, diff and approval screens had to be built. In return the gate is enforceable, and answers do not depend on the admin-only `fdi-obs` stack.
- **B: Langfuse prompt management, with the `production` label meaning live.** The editor, versions and diff come free. But anyone with the Langfuse login could move the label and skip the eval and the approval, and every answer would depend on a laptop stack.
- **C: Prompt files outside the code, reloaded when changed.** This is the cheapest to build. But a file edit on the server is an ungated deploy with no version history.
- **CLI-only editing.** Rejected: reviewing prompt diffs and eval comparisons in a terminal is clumsy. The admin screen is **Prompts & models** (`/prompts`).

## Consequences

- **Positive.**
  - The admin changes a prompt or a model in minutes, with no CI or deploy, and no path takes a draft to Invitees without passing the gate.
  - Every call can be traced to its exact versions: the ledger stores `prompt_version` and `prompt_hash`, and the `model.call` span carries `fdi.model_config.version`.
  - Every change of live has an Audit event naming who, when, and on what evidence.
  - Rollback is one step on either environment.
  - A cheaper model is priced as cheaper everywhere: the ledger, the spend cap and `fdi-agent costs`.
- **Negative.**
  - **Code and registry can disagree.** After a deploy that edits a prompt, the in-code text is only a candidate. Live keeps serving the registry's text until the admin approves the code draft, and a registry outage serves the code text.
  - **`FDI_GPT_DEPLOYMENT` and `FDI_GPT_MODEL` no longer choose the model.** Workers log `llm_registry.settings_drift` when the settings and the live configs disagree.
  - **Five operations are gated by review alone:** `semantic.classify`, `extract.field`, `eval.judge`, `report.write` and `ask.turn`. Each needs its own eval harness later.
  - **Evals cost real model spend against the admin's cap**, and cannot measure write-tool quality because eval runs are read-only.
  - **Model-config changes re-pay cached work.** Any change to a `semantic` or `fog_mapping` model config re-keys those stages' artifacts, even one that only changes the price. An `extract.field` deployment change re-reads every Field read under the old deployment, the next time a run asks for it. A change of only the model, temperature or price re-reads nothing.
  - **Local and prod must stay in step by hand.** The registry references Azure deployments it cannot create, so a promoted model config can name a deployment prod lacks. The test call is the check.
  - **Approval is not instant everywhere.** For up to about 30 s after an approval, workers can still pin the old version while the API already sees the new one.
