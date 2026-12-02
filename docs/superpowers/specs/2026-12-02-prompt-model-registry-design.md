# Prompt and model registry (LLMOps Phase 2): design spec

- **Date:** 2026-12-02
- **Phase:** LLMOps Phase 2. It builds on Phase 1 (LLM observability, epic #107, slices O1–O5, all merged): every call already records its operation, prompt name, version and hash, model build, tokens, cost and trace.
- **Decided with:** the project owner (the only admin), in a brainstorming session on 2026-12-02.

## 1. Intent

The owner wants to **change a prompt's text, or the model a kind of call uses, without a code change or a deploy.**

Today every prompt is a constant in code, and every call uses one Azure deployment. Changing either means a code change, review, CI and a deploy. That pipeline is slow, but it is also the only safety net. Removing the deploy must not remove the safety net, so a change reaches Invitees only once it is **approved**:

1. **An eval covers it and passes.** The change shows **no regression** against the version currently **live**.
2. **The owner reviews it and approves it.**
3. **No eval covers it.** The owner's review alone is the gate (owner's decision).

## 2. Goals, non-goals, anti-goals

**Goals**
- **G1.** Edit any registered prompt as a **draft**. Invitees never see a draft.
- **G2.** Choose the **model per call type** (per `Operation`: `understand`, `research.turn`, `synthesize`, `semantic.classify`, `extract.field`, …). The choice is a separate versioned, gated change.
- **G3.** Run the **eval that covers the operation** against the draft. Show the comparison with live. Block approval on a regression.
- **G4.** **Approve** a draft, making it live for all new work at once. **Roll back** to any earlier live version, also without a deploy.
- **G5.** Every call stays attributable to the exact registry versions it used. Phase 1's ledger and Langfuse fields carry the registry's identity.
- **G6.** Price every call at **its model's** prices: the ledger, the daily spend cap and `fdi-agent costs`.
- **G7.** One **admin-only screen** in FDI for all of it, shaped like the Schema builder (draft → test → compare → publish).

**Non-goals**
- **Canary or percentage rollout, and A/B traffic splits.** Approval switches 100% of new work at once. Gradual rollout belongs to a later Deployment phase.
- **Creating Azure deployments.** The registry *references* deployments that already exist in the Azure subscription. Provisioning stays manual in Azure.
- **New ground truth or new evals.** Semantic classification, the dynamic extraction prompts and the judge prompt have no eval that fits. Building one is separate later work; until then those operations are gated by review only (owner's decision, §6).
- **Langfuse prompt management as the source of truth** (Approach B, rejected; see §3).
- **Re-processing existing Reports automatically** when a stage prompt or model changes (§7.3).
- **Changing tool definitions, the tool registry, graph structure or the answer policy.** These stay in code.

**Anti-goals** (it would be a failure even if it worked)
- **Any path from a draft to live traffic that skips the gate.** That includes an API call, a Langfuse label, a database edit by the app, or a fallback that silently serves an unapproved version.
- **Invitees' answers depending on the `fdi-obs` stack being up.** It is admin-only and laptop-only (Phase 1, D9).
- **A run whose answer was built from two different prompt versions** of the same operation.
- **A cached stage artifact or extraction read served for a prompt or model it was not produced with.**
- **A change with no record** of who approved it, when, and on what eval evidence.

## 3. Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| **A** | **FDI's own registry.** Versioned prompt and model-config rows in FDI's Postgres. FDI runs the eval gate and records the approval. Live versions are cached in each process, with the in-code prompts as the last-resort fallback. Langfuse links each generation to its registry version. | The editing, diff and approval screens must be built. In return the gate is enforceable and the app is independent of `fdi-obs`. | **Chosen by the owner.** |
| B | **Langfuse prompt management.** Edit in the Langfuse UI; the `production` label marks live; model settings go in the prompt's `config` JSON. | Editor, versions and diff come for free. But anyone with the Langfuse login can move `production` and skip the eval and the approval. Every answer would depend on an admin-only laptop stack, unless fenced heavily. | Rejected |
| C | **Prompt files outside the code,** reloaded when changed. | Cheapest to build. But a file edit on the server is an ungated deploy with no version history. | Rejected |

**Where changes are made:** an admin screen in FDI (owner's choice). A CLI-only first step was considered and rejected: reviewing prompt diffs and eval comparisons in a terminal is clumsy.

## 4. Constraints from the current system

- **Prompts.** There are 15 prompt constants (`fdi.core.llm_call.Prompt(name, version, text)`). Nine agent prompts live in `fdi/pipeline/agent_prompts.py` at v1/v2; the others are `semantic_classify`, `fog_mapping`, `extract_field`, `extract_unit`, `ask` and `eval_judge`, at version 0. Their text has **no runtime placeholders**: shared fragments (`_DATA_RULE`, enum lists) are interpolated at import. A prompt is therefore a plain string, which keeps editing simple. The builder must decide whether shared fragments stay shared (§9).
- **Model config is global today.** `FDI_GPT_DEPLOYMENT`, `FDI_GPT_MODEL`, `FDI_GPT_ENDPOINT`/`KEY`/`API_VERSION`. Temperature 0 is fixed in the three Azure clients. There is one `ModelCallPolicy` from settings.
- **Prices are global.** `FDI_LLM_INPUT/OUTPUT_COST_PER_MTOK_USD` and `FDI_USD_TO_INR_RATE` feed the ledger pricing, the per-Invitee daily spend cap and `fdi-agent costs`. `setup-langfuse` pushes the same single price to Langfuse.
- **Every call states a `CallMeta`** (O1): its operation, prompt name, prompt version and prompt hash. The ledger stores these plus `deployment` and `model_version`, and the Langfuse mapper puts `prompt.name`/`version`/`hash` in metadata (O3).
- **Runs record their versions.** `agent_run.versions` snapshots the prompt versions and billed models for each run (ADR-0011).
- **Caches.**
  - The **extraction read cache** is keyed by the model (deployment) and a hash of the prompt (ADR-0004, `core/extractor.py`).
  - **Pipeline stage artifacts** are content-addressed by stage name, stage version, input hash and `key_material`. `fog_mapping` puts its prompt in `key_material`; **`semantic` does not**.
  - A `test_stage_core_digest` test pins each stage's `fdi.core` closure.
- **Evals.**
  - **Agent prompts and `/ask`:** the S1 benchmark (`scripts/eval_answers.py`), with 5 kinds, a baseline in `docs/groundtruth/benchmark/v0/baseline`, and `report_diff`. A full LLM-judged run costs about INR 630.
  - **FOG mapping and extraction:** `scripts/score_pipeline.py` scores against hand-keyed ground truth (TCS, RIL, REMC statements).
  - **Semantic classification and the judge prompt:** no eval.
- **Admin access.** `app_user.is_admin` is set with `fdi-admin grant-admin`; today it only widens the Audit log. There is one admin, the owner.
- **Audit.** `record_audit` / `@audited` write append-only audit events in the same transaction (ADR-0018).
- **Precedent.** The Schema builder already has the draft → dry run → compare → publish flow, with immutable published versions (ADR-0004, 0022, 0023). The registry should feel the same.

## 5. Design

### 5.1 What is versioned

Two independent registries. A change to either is its own draft, eval and approval (owner: "prompts and models change separately" was proposed and not corrected).

**Prompt versions** (`llm_prompt_version`):

| Field | Meaning |
|---|---|
| `prompt_name` | e.g. `research`, `semantic_classify` (the existing `Prompt.name`s) |
| `version` | monotonically increasing per name |
| `text` | the full template |
| `hash` | `prompt_hash(text)` (same function as O1) |
| `status` | `draft` \| `live` \| `retired` |
| `created_by` / `created_at` | |
| `approved_by` / `approved_at` | |
| `eval_run_id` | the evaluation that gated it, or null for a review-only approval |
| `note` | the owner's reason for the change |

At most one `live` and at most one `draft` exist per name.

**Model configs** (`llm_model_config`), per `Operation`:

| Field | Meaning |
|---|---|
| `operation` | |
| `version` | |
| `deployment` | the Azure deployment name |
| `model` | the model family name used for pricing and Langfuse matching, e.g. `gpt-4.1` |
| `temperature` | 0 by default |
| `input_usd_per_mtok` / `output_usd_per_mtok` | |
| `status`, approver, eval and note fields | same as prompt versions |

Endpoint, key and API version stay in settings. Only deployments inside the configured Azure resource can be chosen (§9 for multi-resource).

**Seeding.** On first start (a migration or an idempotent `fdi-registry seed`), every in-code prompt becomes the **`live` version with its current number and identical text**, so names, versions and hashes match what Phase 1 recorded: `research` stays v2, and the six version-0 prompts stay **v0** (*my call: renumbering would show a version change in the ledger and Langfuse where the text did not change*). Every operation gets a **v1 `live` model config** from today's global settings. **Nothing changes in behaviour until the owner edits something.**

### 5.2 How calls use it

- **Resolving.** A small resolver (`fdi.pipeline.registry` or similar) gives the live prompt and model config for an operation. Each process caches the live set, refreshed on a short interval (proposal: 30 s) and on a Postgres `NOTIFY` after an approval. The builder picks the mechanism.
- **Fallback.** If the registry cannot be read at start, the process uses the in-code prompts and settings and logs loudly. *This fallback must never serve a draft.* Once code and registry differ (§5.9), the fallback serves the in-code text, which may not be what was live. That is acceptable for an outage, and it is logged with both hashes.
- **Runs pin their versions.**
  - An **Agent run** resolves the versions of every operation it may use **when it is claimed**, stores them in `agent_run.versions` (extending today's map), and uses them for its whole life, resumes included.
  - A **pipeline stage run** and an **extraction run** pin at start in the same way.
  - So **no answer is built from two versions** (anti-goal), and an approval affects only work that starts after it.
- **Clients.** `CallMeta.prompt_version`/`prompt_hash` come from the resolved registry version. The three Azure clients take the deployment and temperature from the resolved model config, not from settings. `ModelCallPolicy` stays global.
- **Pricing (G6).** Every place that prices a call uses the prices of the model config the call used: the ledger write, the spend cap, `fdi-agent costs`, run cost, and `v_llm_operation_daily` consumers.
  - The ledger row stores the model config version it used (a new nullable column).
  - Past rows keep today's settings-based price.
  - `setup-langfuse` upserts one Langfuse model definition **per distinct model** in the live configs.

### 5.3 Caches and stage artifacts (anti-goal: stale reads)

- **Stage artifacts.** The artifact key of every model-calling stage (`semantic`, `fog_mapping`) must depend on its pinned prompt and model config, via `key_material` or equivalent. A new live version then produces new artifacts, never serves old ones. **The key for the seeded versions stays byte-identical to today's** (*my call*): registry material is added only once the pinned version differs from the seed, so deploying the registry re-pays nothing. `test_stage_core_digest` is updated per its own rule.
- **Extraction reads.** The read cache key already includes the prompt hash and deployment. Keep that true when both come from the registry.
- **Re-paying.** The approval screen tells the owner when a change makes future work re-pay: an `extract.field` model change re-reads every Field on the next run; a stage change makes newly processed Reports miss the cache.

### 5.4 Evaluating a draft

**Which eval covers which operation** (a fixed map in code; the builder may refine it):

| Operations | Eval | Subset |
|---|---|---|
| `understand`, `plan`, `research.turn`, `analytics.turn`, `comparison.turn`, `extraction.turn`, `verify.qualitative`, `synthesize`, `report.write`, `ask.turn` | S1 (`eval_answers.py` logic), **deterministic scores only by default**; the LLM judge is an optional extra the owner can tick (owner's decision) | the benchmark kinds that exercise the operation. Proposal: all kinds for `understand`, `research.turn` and `synthesize`; the matching kinds otherwise |
| `fog.mapping` | `score_pipeline` against the ground-truth statements, scoring the **`fog_mapping` artifact** (the scorer already reads FOG artifacts) | the Reports with ground truth (TCS, RIL, REMC) |
| `semantic.classify`, `extract.field` (incl. `extract_unit`), `eval.judge` | **none: review only** (owner's decision for extraction: a Schema-based extraction eval is later work) | |

**Pass = no regression against live** (owner's decision). The comparison is draft vs live on the **same** items, scored the same way.

- **Running both sides.** Both versions are evaluated together in the same eval run, so data or retrieval drift cannot masquerade as a regression. *Proposal (builder may cache live's result while nothing relevant has changed).*
- **Regression rule (proposal, to be confirmed in planning):**
  - **Deterministic S1:** for each kind, `accuracy`, `citation_validity` and `completion_rate` must not drop. Any item live answered correctly and the draft answers wrong is listed and blocks.
  - **score_pipeline:** no ground-truth value that live matched may be missed.
  - The optional judge's scores are **shown, not gating.**
- **How a draft is evaluated without touching live.**
  - The eval runs the real code paths with **version overrides**, pinned the same way a run pins (§5.2) but to the draft.
  - Overrides are accepted only from the registry's eval runner, never from an Invitee request.
  - Eval runs are marked so their spend is visible as `eval` in the ledger, and so they never write a stage artifact under a live key or an Extracted value as authoritative. The pattern is the Schema builder's draft dry runs (ADR-0023).
- **Cost shown before running.** An estimate from recent runs, as `eval_answers.py` already does.
- **A FOG-mapping eval stops at the stage's own output** (*my call*). It produces `fog_mapping` artifacts under eval-only keys and scores them offline, never running `fog_reason`, the fact service, Neo4j or Milvus for the draft. No shadow namespace for facts or the graph is needed.
- **Results are stored** (`llm_eval_run`): **the exact versions on both sides** (the draft's and live's prompt and model config versions for the operation, and the code revision), the subset, scores per side, the regression verdict, the report artifact and Langfuse trace ids. Approval references the run.
- **Eval evidence goes stale** (*my call*). An eval is valid for approval only while live's versions for that operation, and the draft itself, are still the ones it compared. If live moved (another approval, a rollback, a model-config change) or the draft was edited, the approve endpoint refuses and asks for a fresh eval. A code deploy alone does not invalidate it.

### 5.5 Approval and rollback

- **Approve** (admin only). Allowed when the draft's latest eval passed, or when the operation has no eval (§5.4). It makes the draft `live` and the previous live `retired`, writes an Audit event (`llm_registry.approved`, with versions, eval run and note), and notifies processes to refresh.
- **Override a failed eval?** Not offered (owner: "the eval must pass"). To ship anyway, the owner would change the eval subset or ground truth, which is a separate, visible act.
- **Roll back.** Make any `retired` version `live` again, without an eval (it was live before). This is an Audit event too.
- **Draft lifecycle.** Create (from live, or from any earlier version), edit, eval, approve or discard. Every step is an Audit event.

### 5.6 The admin screen (G7)

A new section, **"Prompts & models"**, visible only to admins. It uses the Monochrome Ledger design system; text is fine, no new visual language. Shape (owner reviewed this sketch in text):

```
Prompts & models                                       (admin only)
─────────────────────────────────────────────────────────────────────
Operation          Live prompt        Model (deployment)   Draft
research.turn      research v3        gpt-4.1 (gpt41)      ● eval passed
synthesize         synthesize v1      gpt-4.1 (gpt41)      —
semantic.classify  semantic v2        gpt-4.1-mini (mini)  ● no eval: review
extract.field      extract_field v1   gpt-4.1 (gpt41)      —

research.turn ▸ Draft (from v3)                      [Run eval] [Approve]
┌ Prompt ─────────────────────────┐ ┌ vs live v3 ─────────────────────┐
│ editable text                   │ │ line diff                       │
└─────────────────────────────────┘ └─────────────────────────────────┘
Model: [gpt41 ▾]  temperature 0  prices $2.50 / $10.00 per M  [Test call]
Eval: S1 research + fact_lookup · draft 23/25 vs live 23/25 → no regression
History: v3 live since 2026-12-10 · v2 · v1          [Roll back to v2]
```

- **Rows and prompts.** The list rows are operations. A prompt shared by several operations shows on each, with a note. The editor shows the prompt and a line diff against live.
- **Test call.** Sends one small request to the chosen deployment and shows the model build Azure reports. It catches a deployment that doesn't exist or can't do tool calls *before* an eval is paid for.
- **Eval panel.** Shows the cost estimate, the "include LLM judge" option, progress, the comparison table and the items that regressed, each linking to its Langfuse trace.
- **History panel.** Every version with its approver, date, note and eval, with "roll back to".
- **API.** Under `/api/v1/admin/llm-registry/...`, gated on `is_admin` server-side. The OpenAPI snapshot and its drift checks are updated as usual.

### 5.7 Observability (keeps Phase 1 honest)

- `CallMeta.prompt_version` and `prompt_hash` are the registry's. A model config change shows as a new `model_config_version` (new ledger column and span attribute, added to `SPAN_KEYS`).
- **Langfuse:**
  - The registry version and hash stay in observation metadata.
  - Optional (§9): publish each live prompt version to Langfuse prompt management as a **read-only mirror**, so generations link to prompts natively. FDI never reads prompts back from Langfuse.
- The "Prompt version comparison" dashboard (Phase 1 §8) becomes directly useful: the same operation across registry versions.

### 5.8 Environments: approve locally, promote to prod (owner's decision)

- **Where editing happens.** Drafts are edited, evaluated and approved on **`local`** (the laptop). The ground-truth Reports, the S1 benchmark corpus and Langfuse are already there.
- **Promotion.** A **promote** step copies approved versions to **`prod`**, as an export file or an admin-only import endpoint (the builder picks). Each promoted version carries its approval evidence: approver, time, eval verdict and scores, eval run id, and the versions compared.
- **Prod does not re-run the eval.** It records the promotion as an Audit event (`llm_registry.promoted`) and makes the version live there.
- **Prod's own screen.** Prod's registry screen shows history and allows **rollback** to any version prod has had live. It does not offer drafting or evals. A prod rollback needs no promotion.
- **Matching.** A version promoted to prod keeps its name, number and hash, so traces and ledgers in both environments refer to the same version.

### 5.9 Prompts changed in code after the registry exists (owner's decision)

- **Code changes become drafts.** At startup (or a deploy step), each in-code prompt is compared with the registry. One whose text differs from **every** registry version of its name becomes a **draft**, marked "from code" with the code revision.
- **Live is unchanged.** The draft still needs its eval (if the operation has one) and the owner's approval before it goes live. Until then live keeps serving the registry's live text.
- **When the screen already holds a draft.** The code change is kept as a second candidate, and the owner chooses. (*builder may simplify: at most one draft per name, the newer replacing the older with a note*)
- **Tools described in a prompt.** A deploy that adds or changes a tool the prompt describes should ship with its prompt draft approved promptly. The screen flags drafts "from code" so this is visible. The builder adds a check that lists unapproved code drafts in `fdi-agent health` output.

## 6. Decisions taken (2026-12-02)

1. **Purpose:** change prompts and per-call-type models without a code deploy.
2. **Gate:** the owner reviews, and the eval must pass. Pass means no regression against live.
3. **No eval for the operation:** the owner's review only.
4. **Models:** chosen per call type (`Operation`).
5. **Approach A:** FDI's own registry in Postgres. B and C were rejected (§3).
6. **Editing:** an admin-only screen in FDI.
7. **Eval cost:** deterministic scores gate; the LLM judge is optional and not gating.
8. **Environments:** edit and approve on `local`, then promote to `prod` with the approval evidence; prod does not re-run the eval (§5.8).
9. **Prompt changed in code:** it becomes a draft through the same gate; live is unchanged until approved (§5.9).
10. **Dynamic extraction prompts:** review only for now; a Schema-based extraction eval is later work.

## 7. Proposals made during design (not corrected by the owner; the builder may refine)

1. **Prompts and model configs are versioned separately,** each with its own gate.
2. **Runs pin versions at start;** approval affects only new work.
3. **Approval switches 100% at once;** no canary.
4. **Each model config carries its own prices;** all pricing follows the config used.
5. **Seeding:** in-code prompts become v1 `live` with identical text; nothing changes until the first edit.
6. **Every draft, eval, approval, discard and rollback is an Audit event.**
7. **Existing Reports are not re-processed automatically** after a stage prompt or model change. New versions apply to newly processed Reports. Re-processing stays an explicit operator action, and its cost is shown.
8. **Both sides of a comparison run in the same eval run** (builder may cache live's result).
9. **The process cache refreshes** on a short interval and on notification after approval.

## 8. Testing

- **Unit:**
  - the resolver (live / draft / fallback, and that a draft is never served without an override);
  - the regression rule;
  - pricing per config;
  - artifact keys change with the prompt version, and are unchanged for the seeded versions;
  - eval evidence is refused once live or the draft moved.
- **Integration:**
  - a prompt changed in code becomes a "from code" draft and live is unchanged;
  - promotion carries the approval evidence; prod refuses drafting and evals but allows rollback;
  - a scripted run pins its versions across an approval made mid-run;
  - approval and rollback write Audit events;
  - a non-admin gets 403 on every registry route;
  - an eval run with a draft override writes no live artifact and no authoritative Extracted value;
  - the ledger prices a call with a non-default model config correctly;
  - the spend cap uses it.
- **Frontend:** the screen's list, editor/diff, eval panel and history, with the drift checks.
- **Release check:** one real draft through the whole flow on `local` (edit → eval → approve → a real question uses it → rollback), then one promotion to `prod`.

## 9. Left to the builder

- **Table and module names,** and the migration number (next after the current head).
- **The cache-refresh mechanism:** polling, `LISTEN/NOTIFY`, or both.
- **How eval runs execute.** As a background job through the existing job/outbox machinery (proposed), and how the existing `eval_answers.py` and `score_pipeline.py` logic is reused in-process instead of over HTTP.
- **Shared prompt fragments** (`_DATA_RULE`, enum lists). Either keep them as fragments the registry splices in, or inline them into each prompt's text at seed time. Inlining is simpler, but then a change to the rule needs a change to each prompt.
- **The exact regression thresholds** (§5.4 proposal), confirmed in planning.
- **Whether to mirror live prompts into Langfuse** (read-only) in this phase or later.
- **Multiple Azure resources.** Supporting deployments in a second Azure resource (another endpoint and key) is out of scope unless trivial; the config then needs an endpoint reference.
- **How the operation → eval map is expressed** (code constant vs table).

## 9a. Calls made after the builder check (owner may correct)

- **Seeded version numbers.** Version-0 prompts keep v0 at seeding (§5.1).
- **Cache keys.** Seeded versions keep today's cache keys byte-identical (§5.3).
- **Stale evals.** Eval evidence goes stale when live's versions or the draft change (§5.4).
- **FOG-mapping eval isolation.** It stops at the `fog_mapping` artifact (§5.4).

## 10. Resolved at approval (2026-12-02)

1. **Regression tolerance: strict.** No drop in any per-kind metric (`accuracy`, `citation_validity`, `completion_rate` for S1; no lost ground-truth match for `score_pipeline`). Every item that regressed is listed, so the owner can see whether it is noise and change the subset or ground truth deliberately if so. There is no tolerance and no override (§5.5).
2. **Prices: pre-filled for known models.** The model-config editor pre-fills the input and output USD prices for known Azure OpenAI models from a small table kept in code (e.g. `gpt-4.1`, `gpt-4.1-mini`, `gpt-4.1-nano`, `gpt-4o`, `gpt-4o-mini`), with the table's as-of date shown. The owner can override them, and must enter prices for a model the table does not know. Prices are part of the versioned config, so a price correction is a model-config change like any other.

The owner approved this design on 2026-12-02.
