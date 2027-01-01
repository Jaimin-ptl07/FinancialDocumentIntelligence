# FDI documentation

This is the map of everything under `docs/`. For what FDI is and how to run it, start at the [root README](../README.md). For the domain vocabulary (Company, Report, Concept, Observation, Claim, Evidence, …), see [`CONTEXT.md`](../CONTEXT.md).

## Where to start

| If you want to… | Read |
|---|---|
| understand the system end to end | [`technical/`](technical/README.md): seven chapters (overview, tech stack, backend, data stores, API, frontend, setup & operations) |
| find where code lives, or add a module, route, stage or CLI | [`architecture/modular-monolith.md`](architecture/modular-monolith.md) |
| follow one Report through the ingestion pipeline | [`architecture/pipeline-end-to-end.md`](architecture/pipeline-end-to-end.md) |
| understand the research agent | [`architecture/2026-11-21-agent-system-design.md`](architecture/2026-11-21-agent-system-design.md), then ADRs 0008–0013 |
| know why something is the way it is | [`adr/`](adr/) |
| run, deploy or operate it | [`operations/`](operations/) |
| measure quality | [`groundtruth/`](groundtruth/README.md) |

## `adr/`: Architecture Decision Records

| # | Decision |
|---|---|
| [0001](adr/0001-run-archived-minio-mirrored-cve-accepted.md) | Run the archived MinIO image, mirrored to GHCR and pinned by digest; CVE-2025-62506 accepted |
| [0002](adr/0002-app-level-jwt-gate.md) | App-level JWT gate: short access token plus rotating httpOnly refresh cookie |
| [0003](adr/0003-company-identity-is-the-cin.md) | A Company's identity is its CIN; `doc_key` identifies only a Report |
| [0004](adr/0004-immutable-extraction-schema-versions-single-draft.md) | Extraction schema versions are immutable, with a single draft and per-Field caching |
| [0005](adr/0005-location-based-evidence-identity-query-time-scope.md) | Evidence ids are location-based; Company and Fiscal-year scope is resolved at query time |
| [0006](adr/0006-financial-facts-are-a-rebuildable-projection.md) | Financial facts are a rebuildable Postgres projection |
| [0007](adr/0007-deterministic-services-own-financial-computation.md) | Deterministic services own financial computation; the Metric catalogue is closed |
| [0008](adr/0008-langgraph-agent-runtime-inside-celery.md) | LangGraph is the agent runtime, run inside Celery |
| [0009](adr/0009-postgres-checkpointer-in-its-own-schema.md) | The LangGraph checkpointer lives in its own Postgres schema |
| [0010](adr/0010-transactional-outbox-for-queued-requests.md) | Every queued request goes through a transactional outbox with a relay |
| [0011](adr/0011-hierarchical-supervisor-with-registered-specialists.md) | A hierarchical supervisor delegates to registered specialists |
| [0012](adr/0012-evidence-first-answers-only-verified-claims.md) | Evidence-first answers: only verified Claims reach the answer |
| [0013](adr/0013-specialist-writes-research-sessions-and-reports.md) | Specialists can write; Research sessions and reports persist |
| [0014](adr/0014-company-centric-frontend-fetch-sse-generated-types.md) | Company-centric frontend; fetch-based SSE; generated API types |
| [0015](adr/0015-agent-observability-otel-to-sentry-release-checks.md) | Agent observability: OpenTelemetry to Sentry; eval suites are release checks |
| [0016](adr/0016-agent-worker-queues-stay-shared-until-measured.md) | Agent worker queues stay shared until a measurement says otherwise |
| [0017](adr/0017-four-section-navigation-and-design-system-v2.md) | Four-section navigation and design system v2 (palette, type and navigation parts superseded by 0028) |
| [0018](adr/0018-audit-events-append-only-same-transaction.md) | Audit events are append-only and written in the same transaction |
| [0019](adr/0019-research-chat-streams-only-policy-passed-answers.md) | Research chat streams only policy-passed answers |
| [0020](adr/0020-upload-into-a-company-is-an-assertion-checked-against-the-cin.md) | Uploading into a Company is an assertion, checked against the CIN |
| [0021](adr/0021-agent-activity-inline-from-bounded-run-events.md) | Agent activity is shown inline, built from bounded run events |
| [0022](adr/0022-one-schema-builder-system-schemas-forks-and-change-notes.md) | One schema builder: system schemas, forks, change notes |
| [0023](adr/0023-draft-extraction-runs-are-dry-runs-compared-by-field-identity.md) | Draft extraction runs are dry runs, compared by Field identity |
| [0024](adr/0024-llm-traces-with-content-go-to-self-hosted-langfuse-sentry-stays-content-free.md) | LLM traces with content go to self-hosted Langfuse; Sentry stays content-free |
| [0025](adr/0025-prompts-and-models-are-versioned-in-fdi-gated-by-eval-and-admin.md) | Prompts and models are versioned in FDI, gated by an eval and an admin |
| [0026](adr/0026-structure-graph-lives-in-postgres.md) | The structure graph lives in Postgres (Neo4j removed) |
| [0027](adr/0027-modular-monolith-by-business-module.md) | The backend is a modular monolith packaged by business module |
| [0028](adr/0028-quiet-precision-design-system-and-grouped-navigation.md) | Quiet precision: one accent, semantic tokens, grouped navigation |
| [0029](adr/0029-corrections-need-permission-from-atlas.md) | Corrections of Extracted values need permission from Atlas (pilot, off by default) |
| [0030](adr/0030-a-cut-off-figure-is-put-back-when-it-is-read.md) | A figure the model cut off at a separator is put back when it is read |
| [0031](adr/0031-report-steps-are-leased-and-dispatched-from-postgres.md) | The steps of a Report are leased and dispatched from Postgres |

## `technical/`: code-level reference

[`technical/README.md`](technical/README.md) gives the reading order for the seven chapters. Version numbers and counts in it were last checked against `main` on 2026-12-12.

## `architecture/`

**Current:**

| Document | Covers |
|---|---|
| [`modular-monolith.md`](architecture/modular-monolith.md) | The backend tree, import rules, how to add things, the research trace |
| [`modular-monolith-path-map.md`](architecture/modular-monolith-path-map.md) | Old path → new path, for the 2026-12 restructure |
| [`modular-monolith-rulings.md`](architecture/modular-monolith-rulings.md) | Rulings made during the restructure |
| [`pipeline-end-to-end.md`](architecture/pipeline-end-to-end.md) | One Report through every stage |
| [`2026-11-21-agent-system-design.md`](architecture/2026-11-21-agent-system-design.md) | Agent system design (specs S1–S10) |
| `field-extraction-schema*.json` | Standard extraction schemas. v4.3 is current and seeds the 578 Concepts; the per-statement files are its parts. |
| [`taxonomy/`](architecture/taxonomy/) | The source taxonomy spreadsheet, plus normalized and reasoned JSON |
| [`research/`](architecture/research/) | Research notes: SP-7 structural gaps in Azure DI, alias triage |

**Historical** (each carries a status banner):

| Document | Covers |
|---|---|
| [`ingestion-roadmap.md`](architecture/ingestion-roadmap.md) | Sub-projects SP-1 … SP-16 |
| [`retrieval-roadmap.md`](architecture/retrieval-roadmap.md) | RT-1 … RT-8 |
| [`2026-07-19-ingestion-audit-and-improvement-plan.md`](architecture/2026-07-19-ingestion-audit-and-improvement-plan.md) | The July 2026 audit |

## `roadmap/`

The current plan. Each epic is also a GitHub issue labelled `epic`.

| Document | Covers |
|---|---|
| [`2026-12-30-next-epics.md`](roadmap/2026-12-30-next-epics.md) | Next epics E1 … E17: shared rules, analyst workflows, data contract, open decisions |

## `operations/`

| Document | Covers |
|---|---|
| [`atlas-corrections.md`](operations/atlas-corrections.md) | Corrections that need approval in Atlas: turning it on, stuck ones, testing |
| [`laptop-stack.md`](operations/laptop-stack.md) | Running on a laptop: the overlay, memory measurements, WSL2 settings |
| [`deploy-day-runbook.md`](operations/deploy-day-runbook.md) | Production deploy with `docker/compose.prod.yml` behind Caddy |
| [`report-processing.md`](operations/report-processing.md) | Stopped steps, outages, Batches, alerts, settings |
| [`release-checklist.md`](operations/release-checklist.md) | What to run before a release (eval suites, failure matrix) |
| [`llm-observability.md`](operations/llm-observability.md) | The self-hosted Langfuse stack: setup, retention, the registry workflow |
| [`failure-matrix/`](operations/failure-matrix/) | Measured fault-injection results (S10, E2) |

## `redesign/`: the frontend redesign

The 2026-12 "quiet precision" redesign of the frontend (ADR-0028, PR #159):

| Document | Covers |
|---|---|
| [`AUDIT.md`](redesign/AUDIT.md) | The Phase 0 audit of the frontend before the redesign |
| [`PLAN.md`](redesign/PLAN.md) | The phased plan, the backend asks, and how it was built (§7, "As built") |
| [`screenshots/`](redesign/screenshots/) | Screenshots of the redesigned screens by phase, in both themes |

For how the frontend works now, see [`technical/06-frontend.md`](technical/06-frontend.md) and [`frontend/README.md`](../frontend/README.md).

## `groundtruth/`: evaluation data

Hand-keyed statement truth (TCS, RIL, REMC) for `scripts/score_pipeline.py`. The benchmarks:
- `/ask` benchmark v0: 96 items, with a recorded baseline;
- an adversarial set;
- Layer 7 user-simulation scenarios: 30 scenarios across 10 categories, run by `scripts/eval_user_scenarios.py`.

See [`groundtruth/README.md`](groundtruth/README.md).

## `superpowers/specs/` and `superpowers/plans/`

These are the dated design specs and implementation plans for each piece of work, from the 2026-07-15 project setup to the 2026-12 restructure. They record intent **at the time of writing**. For how things work now, prefer the ADRs and the code.

## `agents/`

Notes for AI coding agents working in this repo: [`domain.md`](agents/domain.md) (how to use `CONTEXT.md` and the ADRs) and [`issue-tracker.md`](agents/issue-tracker.md) (GitHub Issues through `gh`).

## `plans/`

[`plans/`](plans/) holds one early standalone plan (2026-07-25, cell-precise bounding regions).
