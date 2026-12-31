# FDI: next epics

**Status:** draft, updated 2026-12-31. The epic list is broadly agreed; E17 (model providers and own keys) was added on request. Amended the same day with shared contracts, analyst workflows and deeper requirements for most epics. The decisions at the end are still open, and nothing here is approved to build.

**How to read it:** "Exists" and the readiness table describe what is built. Everything under scope, contracts, quality bars and "Done when" is **proposed**. Numbers marked "proposed target" or "target to validate" are not commitments.
**GitHub epics:** opened 2026-12-31; issue numbers are in the overview table. This document holds the shared rules and contracts. Change an epic's scope here first, then in its issue.
**Next step for each epic:** when it is picked, design, plan, then tickets as sub-issues.

## Direction

FDI is a financial research product for analysts, first for independent equity researchers and small teams. It is also the proving ground for advanced agent engineering. When the two conflict, the product wins: MCP, A2A, memory or new monitoring tools are added when a research need or a real engineering requirement calls for them.

## Rules for every epic

An epic is finished only when all of these hold. They are what "depth" means here.

1. **Traceable:** every figure or statement shown opens its source: report, page, formula and inputs.
2. **Calculated, not guessed:** FDI's code computes and checks figures. The model plans and explains.
3. **Honest gaps:** missing, not comparable and not verified are shown with the reason, never filled in.
4. **Measured:** the epic adds its own test set, records a baseline before the change and shows the result after it. No existing score drops.
5. **Tested under failure:** each new dependency or background job has failure tests.
6. **Safe:** text from a report is untrusted, and the model never grants itself access.
7. **Costed:** the running cost per use is measured and stays inside the daily limits.
8. **Usable:** the screen handles empty, loading, partial and error states, and a full user journey is tested in the browser.
9. **No parallel architecture:** extend the existing modules (ADR-0027). A new module needs a reason in its design.
10. **Product validated:** each product-facing epic demonstrates at least one meaningful analyst workflow (W1-W7 below) from start to deliverable, not only backend functions.
11. **Reproducible:** calculations, findings and reports can be rebuilt from recorded inputs, versions and evidence.
12. **Permission consistent:** the same request gets the same decision through the screen, API, workers, agents and MCP.
13. **Observable by design:** each major workflow has measured quality, time, cost, completion and failure behaviour.

Rules 10-13 are checked through each epic's own "Done when" list. An epic's design states how it meets every rule, or why a rule does not apply.

## Is the repository ready?

**Yes for the architecture, not yet for the data or the project setup.**

| Area | State on 2026-12-30 |
|---|---|
| Code structure | Ready. 13 business modules with enforced import rules; strict types, lint, unit, integration and migration checks in CI |
| Agent runtime | Mostly ready. Budgets, tool checks, time limits, approvals, call ledger, resume and cancel exist; 13/13 recorded failure scenarios pass |
| Model choice | Partly ready. Each of the 14 kinds of model call has its own versioned model setting, with test, approval, rollback and pricing. All of them must use the one Azure OpenAI resource whose key is in the server settings. No provider choice, and nowhere to store a key safely |
| Calculations | Partly ready. 13 metrics; peer and yearly comparison rules exist, one metric per request |
| Report processing | **Not ready for volume.** No automatic retry found for a failed step. 15 failed step records and 3 left as "running" since August and November |
| Financial data | **Not ready for screening.** 4 companies, 2-3 years each. No company has a sector. No restated figure has been recorded |
| Cash flow | Partly ready. Figures exist for 3 companies, but the TCS consolidated totals for investing and financing are missing. There are no cash flow metrics or checked answers, and the field codes still need sign-off |
| Statement checks | Code exists with three rule types, but the live database holds **no** check results |
| Report sections | Only 8 section types. Risk, governance, related parties and segments are not separate types |
| Project setup | No licence, contribution guide, security policy, or issue and pull request templates. `main` is unprotected. The frontend has two lock files |

## Overview

| # | Epic | Size | Needs |
|---|---|---|---|
| **Phase 0** | **Foundations** | | |
| E1 | Repository readiness (#195) | M | D1 |
| E2 | Reliable report processing (#15) | L | - |
| E3 | Trusted financial data and coverage (#196) | L | E2, D2, D3, D4; D13 for restated comparisons |
| E4 | Document structure and cross-references (#14) | M | - |
| **Phase 1** | **Dependable runtime and core analysis** | | |
| E5 | Agent Harness v1 (#197) | L | - |
| E6 | Metrics, history and peer research (#198) | L | E3 for useful data; D13 for restated history |
| E7 | Statement intelligence and earnings quality (#199) | L | E3, E4 |
| E17 | Model providers and bring your own key (#209) | L | D10, D11, D16; #124 finished first |
| **Phase 2** | **The research product** | | |
| E8 | Management, risk and commitment research (#200) | L | E3, E4 |
| E9 | Research reports and snapshots (#201) | L | E3, E6; E7 and E8 add sections; D15 |
| E10 | Financial screener (#202) | M | E3 at wider coverage, E6 |
| **Phase 3** | **Operate and extend** | | |
| E11 | Agent operations console and metrics (#203) | M | E5 |
| E12 | MCP and external tools (#204) | L | E5, E6, E9 |
| E13 | Analyst copilot (#205) | L | E5, E6, E9 |
| **Phase 4** | **Proactive and collaborative** | | |
| E14 | Filing monitoring and alerts (#206) | L | E2, E7, D5, D6 |
| E15 | Sharing, teams and enterprise access (#207) | L | E9, D7 |
| E16 | Public benchmark and open-source launch (#208) | M | E1; published in stages |

Sizes are relative. Two tracks can run side by side: **data** (E2 → E3 → E6) and **runtime** (E5, with E17 stage 1 alongside). E4 can start at any time. E17 has the last number because it was added last; its place is Phase 1.

### Dependency notes

**Must come first**
- **E3 → E6, E7, E8, E10:** all of them use the Financial Data Quality Contract. The contract and accepted facts are needed first, not E3's full company coverage.
- **E4 → E7, E8:** notes, risks and related parties need the section types and references.
- **E5 → E11, E12, E13:** they show, expose or drive the one guarded runtime.
- **E6 → E9**, and **E9 → E12, E13, E15**.
- **E2 and E7 → E14.**

**Works together, not blocking**
- **E17 stage 1 and E5:** the best order is stage 1 first, so the guard is built against the provider interface. E5 can start without it, using the current Azure client behind the same boundary. E5 never waits for other providers, personal keys or backup models.
- **E7 and E8 → E9:** they add report sections; E9 can ship its first templates with E6 alone.
- **E14 → E6:** trailing-twelve-month metrics need quarterly figures, which arrive with E14.
- **E9 → E14:** change detection supplies "affected research" for alerts. Without it, alerts ship without that part.
- **E17 → E12:** both use one shared check for outside addresses. Whichever comes first builds it.

---

## Product Validation and Analyst Workflow Requirements

This section applies to every product-facing epic. **No customer validation has been done yet.** Everything here is a hypothesis until analysts confirm it.

### Who it is for (to validate)

| Persona | Job to be done | Assumed pain today |
|---|---|---|
| Independent equity researcher | Form and defend a view on a listed company | Copying figures from PDFs into spreadsheets; checking units and basis by hand |
| Analyst in a small research team | Cover a sector and publish regularly | Rebuilding peer tables each year; tracing old figures to their source |
| Credit or due-diligence analyst | Find what could go wrong before a decision | Reading notes and audit reports line by line; missing year-on-year changes |

The first persona leads when needs conflict. The others are considered only where the same work serves them.

### Analyst workflows

| # | Workflow | Main epics |
|---|---|---|
| W1 | Company research | E3, E4, E5, E8 |
| W2 | Historical financial analysis | E3, E6 |
| W3 | Multi-company and peer comparison | E3, E6, E10 |
| W4 | Earnings-quality investigation | E4, E7 |
| W5 | Management guidance versus actual performance | E4, E8 |
| W6 | Research report preparation | E9 |
| W7 | Continuous company and filing monitoring | E14, with E7, E8 and E9 |

**W1. Company research**
- **Objective:** understand how a company makes money, how it has performed and what could change that.
- **Starts from:** a company page, or a question in Research chat.
- **Data:** accepted facts, note and commentary text, segments, risks.
- **Interaction:** ask, open sources, follow up, save useful conclusions.
- **System:** plans the work, shows progress, answers only from verified Claims.
- **Deliverable:** a Research session with saved Findings.
- **Evidence:** every figure and statement opens its Report and page.
- **Failure and missing data:** names the Reports or years FDI does not hold; lists unverified statements separately.
- **Complete when:** the analyst's question is answered or its gaps are explained, and at least one Finding can be saved.

**W2. Historical financial analysis**
- **Objective:** see how a company's performance changed over several years, and why.
- **Starts from:** a company, basis and range of years.
- **Data:** facts and metrics for each year, restatements, period ends.
- **Interaction:** choose metrics, change basis, open a figure, ask about a change.
- **System:** calculates in code and marks gaps, restated years and breaks in comparability.
- **Deliverable:** a multi-year table and chart, exportable or saved as a Finding.
- **Evidence:** each cell opens its formula, inputs and source pages.
- **Failure and missing data:** a missing year stays visible as a gap; trends are not drawn across it.
- **Complete when:** every requested cell shows a value or a stated reason.

**W3. Multi-company and peer comparison**
- **Objective:** judge a company against others that are fairly comparable.
- **Starts from:** a company, a saved peer group or a screen result.
- **Data:** the same metrics, years and basis for every peer.
- **Interaction:** edit peers, pick metrics, rank, export, ask why two companies differ.
- **System:** checks comparability cell by cell; calculates medians and ranks.
- **Deliverable:** a peer table, chart or spreadsheet, and a saved Finding.
- **Evidence:** both sides of every difference open their inputs.
- **Failure and missing data:** a peer with missing data stays in the table with the reason and is left out of the median visibly.
- **Complete when:** the comparison is saved with its peers, years, basis and exclusions.

**W4. Earnings-quality investigation**
- **Objective:** decide whether reported profit is supported by cash and sustainable items.
- **Starts from:** a triggered signal, or a company and year.
- **Data:** the three statements, relevant notes, earlier years.
- **Interaction:** open a signal, review inputs, start an investigation, confirm or dismiss.
- **System:** rules raise the signal; the agent investigates it.
- **Deliverable:** a reviewed signal with explanation, counter-evidence and open questions.
- **Evidence:** the rule, threshold, inputs and note text.
- **Failure and missing data:** a rule that cannot run says which input is missing; a suspected reading error goes to data review instead.
- **Complete when:** the signal is confirmed, dismissed with a reason or left open with stated unknowns.

**W5. Management guidance versus actual performance**
- **Objective:** judge how reliable management's targets have been.
- **Starts from:** a company, or one guidance statement.
- **Data:** guidance in earlier Reports, later accepted facts, changes and withdrawals.
- **Interaction:** review extracted guidance, confirm the match, see the variance.
- **System:** matches target to actual by metric, period, basis and unit.
- **Deliverable:** a guidance history with outcomes.
- **Evidence:** the original statement and the actual figure, side by side.
- **Failure and missing data:** a target with no comparable actual is shown as such; it is never scored as missed.
- **Complete when:** each reviewed target has an outcome or a reason it cannot be judged.

**W6. Research report preparation**
- **Objective:** produce a professional document that can be defended later.
- **Starts from:** a Research session with verified Findings.
- **Data:** Findings, Evidence snapshots, tables and charts.
- **Interaction:** choose a template, edit, review, approve, export.
- **System:** drafts from verified Findings, keeps citations and re-checks edited claims.
- **Deliverable:** an approved, frozen Research report in the chosen format.
- **Evidence:** citations survive editing and export.
- **Failure and missing data:** unsupported statements are flagged before approval; empty sections say why.
- **Complete when:** the approved version can be reopened with identical figures and sources.

**W7. Continuous company and filing monitoring**
- **Objective:** learn promptly what changed at a followed company and whether it matters.
- **Starts from:** a follow list.
- **Data:** new and revised filings, earlier facts, signals, guidance and Findings.
- **Interaction:** set thresholds, open an alert, see affected research, mark as handled.
- **System:** detects, processes, compares and alerts within a spending limit.
- **Deliverable:** an alert with the change, its evidence and affected research.
- **Evidence:** old and new sources, both openable.
- **Failure and missing data:** shows when a source was last checked and which filings failed.
- **Complete when:** the analyst can act on or dismiss the alert without opening the whole filing.

### How we validate

1. **Before designing a product-facing epic:** interview analysts, map their current workflow step by step and record where time and errors occur.
2. **Design partners:** a small group who use FDI on their own companies and agree to regular feedback (D12).
3. **During the epic:** watch analysts complete the workflow on a prototype or early version.
4. **After release:** measure use, collect feedback and record what changed because of it.

Interview notes stay private. The repository holds only anonymous conclusions, marked with the number of people behind them.

### Success measures (targets to validate)

No baseline exists. The proposed targets below start the discussion; confirm or replace them after the first design-partner sessions.

| Measure | How it is measured | Target to validate |
|---|---|---|
| Task completion | Share of workflow attempts finished without help | 80% |
| Research time saved | Same task with the analyst's current method and with FDI | 50% less time |
| Evidence usefulness | Share of opened sources the analyst says settled the question | 80% |
| Repeat usage | Design partners using FDI in at least 3 of 4 weeks | Half of them |
| Satisfaction | Short rating after each workflow | 4 out of 5 |
| Willingness to pay | Interview and a concrete offer, not a survey alone | No target until interviews |

Speed never counts as success if accuracy or evidence gets worse.

---

## Financial Data Quality Contract

One shared contract for every figure in FDI. **E3 builds and enforces it. E6, E7, E8 and E9 use it unchanged**, and E10 and E12 inherit it. It extends today's Observations and Financial facts; it is not a second store.

### What every figure carries

| Dimension | Rule | Today |
|---|---|---|
| Company identity | FDI's Company, identified by CIN | Exists |
| Financial concept | A tag from the standard taxonomy | Exists |
| Financial period | Fiscal year, plus duration or point in time | Exists for annual figures |
| Fiscal year end | Exact period end date | Column exists; may be empty |
| Reporting basis | Standalone or consolidated; unknown stays unknown | Exists |
| Currency | As reported | Exists |
| Original reported unit | As printed, for example "₹ crore" | Exists |
| Normalized unit | One base unit per currency | Exists |
| Original reported value | Exactly as printed; never overwritten | Exists |
| Normalized value | Where applicable, with the conversion used | Exists for units; no currency conversion |
| Report and report version | The exact version read | Exists |
| Evidence reference | Page, table and cell or passage | Exists |
| Extraction provenance | How it was read, and by which step, prompt and model versions | Partly |
| Verification status | See the acceptance contract | Partly: passed, failed or unchecked |
| Restatement status | Restated or not, with the original linked | Exists; none recorded yet |

### Data states

These are different states and never stand in for one another. Existing names are kept, and new ones extend them. Final names are settled in E3's design.

| State | Meaning | Existing name to use or extend |
|---|---|---|
| Missing | FDI should have it and does not | Gap reasons `no_report`, `not_processed`, `missed`; `not_found` until someone checks |
| Zero | The Report printed the number 0 | A real value of 0 |
| Printed nil | The Report printed the line as "-" | Fact status `not_reported`. Not converted to 0 in storage |
| Not disclosed | A check confirmed the Report does not give it | New. Today it is hidden inside `not_found` |
| Not applicable | It has no meaning for this company or sector | New `not_applicable` |
| Not computable | A calculation lacks an input or has a zero denominator | Metric status `not_computable` |
| Not comparable | Values exist but may not be combined or set side by side | Metric status `not_comparable` |
| Not verified | A value or statement has not passed its checks | `not_verified` exists for Findings and answers; facts use `unchecked` or `failed` |
| Conflicting sources | Reports disagree and it is not a restatement | "Sources differ" |

- Every state travels with its reason to screens, exports, agents and MCP.
- No state other than zero is ever calculated as zero. If a formula may treat a printed nil as zero, its definition says so and the result shows it.
- Only a person or a tested rule can set "not disclosed" or "not applicable". A failed search cannot.

### Normalization rules
- **Unit:** store the printed value and unit, then derive the normalized value by a fixed rule. An unknown unit blocks calculations.
- **Currency:** never convert silently. A converted value names the rate, rate date, rate type (average for flows, closing for balances) and source. Until D14 is settled, different currencies are `not_comparable`. Ratios may still be compared where the metric allows it.
- **Period alignment:** compare only the same kind and length of period. A 9- or 15-month year is flagged and never annualised silently.
- **Year ends:** different period ends are shown and judged by the comparability rule. FDI does not shift figures to fit.
- **Basis:** standalone and consolidated are never mixed. If only one exists, the screen says which.
- **Traceability:** any normalized value leads back to its printed value in one step.

### Restatements and conflicts
- Original and restated values both remain, each linked to its own Report.
- Detection is deterministic: the same statement line, printed differently by a later Report, beyond rounding.
- Any other disagreement is "Sources differ", never called a restatement.
- **Which value is used:** today's fixed rule stays the starting point. An analyst's correction wins, then the latest Report, with statement face before note, before accepted extraction, before composed. The rule has a version and each fact records why its value was chosen.
- When a chosen value changes, FDI lists the affected metrics, signals, Findings and Research reports.

### Company identity
- **Aliases and name changes** are dated and point to one Company.
- **CIN changes** (for example after a change of state or listing status) link old and new identifiers to the same Company, with evidence.
- **Mergers, demergers and restructuring** are recorded as dated events. They mark a break in comparability; histories are never joined automatically.
- An uncertain match waits for a person, as Reports awaiting confirmation do today.

### Acceptance contract
A figure can be used in analytics and screening only when all of these hold:
1. Company, concept, period, basis, currency and unit are known.
2. Its evidence opens and shows the printed value.
3. No related statement check failed. A check that could not run is recorded as such.
4. It has no unresolved source conflict.
5. Its Report passed the Report-level acceptance check.

Each figure is then **accepted**, **accepted with warnings** (which travel with it) or **held for review**. Held figures can be viewed, but are not used in metrics, signals or screens.

**Confidence is not correctness.** An extraction confidence score can send a figure to review; it can never make it accepted or verified. Accuracy is measured only against values a person keyed independently from the printed Report.

---

## Phase 0: Foundations

### E1. Repository readiness
**Goal:** the repository can carry a long programme of work and accept outside contributors.

**Scope**
- Licence, contribution guide, security policy, code of conduct.
- Issue forms for epic, spec, ticket and bug; a pull request template that asks for evidence and risk.
- Phase milestones, area labels and a project board; protection for `main` that requires CI.
- One frontend lock file; automated dependency updates; a browser smoke test in CI.
- Settle old epics: close #17; finish or close #16 and #124; keep #14 and #15 as E4 and E2; schedule #191.
- Decide what to do with untracked local work: `AGENTS.md`, `backend/art.pkl`, the engineering case study, exploratory tests and `eval-runs/`.

**Self-hosted deployment experience**

E1 documents and tests the first two profiles. E16 completes the others.

| Profile | For | Owner |
|---|---|---|
| Local development | Contributors | E1 |
| Self-hosted, one user or a small team | An analyst running their own copy | E1 |
| Hosted demonstration | The Gated demo today; a Public demo later | E16 |
| Production-oriented | Unattended use with monitoring and recovery | E16, with D6 |

- Docker Compose setup from a clean machine, with stated memory and disk needs.
- One configuration reference: required, optional and secret settings, and safe defaults.
- Model provider setup, extended when E17 lands.
- Sample Reports, already processed, so the product can be explored without paid OCR.
- Database migrations, upgrade steps and how to go back.
- Backup and restore for Postgres and stored files, plus how to rebuild search indexes.
- Troubleshooting for the common failures, and a contributor path from clone to pull request.

**Done when**
- A new contributor can set up, test and open a pull request using only the documents.
- A failing check blocks a merge.
- On a clean machine, a person follows the self-hosted guide to a working FDI with sample Reports, without help.
- A backup is restored into an empty installation, and facts, Research sessions and files match.
- Every external service is listed with what it does, whether it is optional and its cost basis.

### E2. Reliable report processing (#15)
**Goal:** loading dozens of reports needs no babysitting.

**Exists:** repeat-safe steps with stored results, late acknowledgement, step records.

**Scope**
- A failure suite and **baseline first**: worker killed mid-step, broker restart, Postgres, MinIO or Milvus down, Azure limits and timeouts, duplicate messages, a message that always fails, a burst of uploads.
- Classified retries with backoff; a holding area for steps that keep failing, with inspect and replay.
- Leases and a sweeper for steps stuck as "running"; recovery when the last of several parallel steps is lost.
- Separate queues and limits for Azure work and local work; backpressure on bulk loads.
- Batch loading: progress, cost so far, pause, resume and a spending stop.

**Quality bar**
- Each pattern is kept only if it improves the measured baseline.
- A replay never duplicates facts, search entries or paid calls that already succeeded.

**Done when**
- One command prints before and after: completion rate, recovery time, throughput and slowest-case time per report.
- Every tested fault ends in recovery or a clear failed state with a reason. Nothing stays "running".
- A batch of 10 reports finishes with a worker killed partway through.
- Completion, time, cost and failures per Report are recorded for every batch, not only in the test suite.

### E3. Trusted financial data and coverage
**Goal:** enough companies and years, with accuracy known before analysts rely on them.

**Exists:** company identity by CIN, facts with sources, restatement columns, a scoring script, checked answers for TCS, RIL and REMC.

**Scope**
- Company catalogue: sector and industry, aliases, reporting unit, financial year end.
- Loading programme: 5 IT services companies over 3 years, then a second sector, then wider coverage for screening, then 5-10 years for selected companies.
- Cash flow: approve the field codes, fix missing totals, add checked answers.
- Fix known misses, starting with the four missing TCS consolidated figures.
- Restatements: detect a changed prior-year figure, keep both values and link both sources.
- A coverage page: which company, year and basis has which figures, and why any are missing.
- An acceptance check for each report before its facts are used in comparisons, following the acceptance contract.

**Implements the Financial Data Quality Contract.** E3 delivers its dimensions, states, normalization, restatement, identity and acceptance rules in the existing facts and companies modules. Specifically:
- Add the missing states and stop treating "not found" as "not disclosed".
- Make the acceptance decision a stored, versioned result for each figure and Report, with reasons.
- Record company events: alias, name change, CIN change, merger, demerger, restructuring.
- Version the rule that chooses a value, and record why each value was chosen.
- Record which metrics and Findings use each fact, so a change can be traced forward.
- Review queue for held figures, source conflicts and uncertain company matches.

**Quality bar**
- Checked answers are keyed from the printed page by a person, never from FDI's own output.
- Accuracy is reported per statement and per company, not only as an average.
- Wrong figures count as worse than missing figures.

**Done when**
- The first five companies have three comparable years each.
- On the checked set there are no wrong headline figures, and at least 95% are found. (Proposed target; confirm after the first baseline.)
- A known restated figure appears with both values and both sources.
- Every contract dimension is present, or explicitly unknown, for every accepted figure.
- Tests cover each data state and prove that none is silently turned into another, or into zero.
- Only accepted figures reach metrics and screens, whatever their extraction confidence.
- A name change and a CIN change keep one history; a merger shows a break.
- **Workflow:** W2 works for the first five companies, with every gap explained.

### E4. Document structure and cross-references (#14)
**Goal:** a note that spans pages, or "refer note 8", is followed correctly. Research and note questions are FDI's weakest area: 4 of 11 on the benchmark.

**Scope**
- Join sections and notes across pages; handle the table cases missed today.
- Resolve references to notes, pages and schedules into graph links that retrieval can follow.
- Add section types: risk, governance, related parties, segments, contingent liabilities, audit matters.
- Version the new steps, and reprocess existing reports without repeating OCR.

**Done when**
- Extraction scores do not drop, and the targeted misses are fixed.
- References are scored for precision and recall on a hand-checked set.
- Note-question accuracy improves over its recorded baseline.
- Every new section type records the Report version and location of its text, ready for E7 and E8.

---

## Phase 1: Dependable runtime and core analysis

### E5. Agent Harness v1
**Goal:** long, multi-company research runs finish predictably and within policy. This **completes** the current runtime; it does not replace it.

| Part | Already there | To add |
|---|---|---|
| **Tool contract** | Typed inputs, read/write class, allowed agents, time limit, one safe retry, result cap | Typed output checks; per-tool permission, retry, size and repeat-safety settings; typed error codes |
| **Execution guard** | Admission check, budgets, approval gate, daily cost limit | One documented guard covering run state, cancellation, lease, budget, permission and per-tool limits; every decision recorded |
| **Dependency protection** | Time limits | Circuit breakers; separate limits per dependency, so one failure doesn't take down the rest |
| **Durable runs** | Checkpoints, leases, sweeper, resume, write ledger | Tests that kill a real worker process; 25+ step runs; checks on writes whose outcome is unknown; clear interrupted and recovering states where today's states don't cover them |
| **Coordination** | Task dependencies, parallel specialists, typed claims | Re-planning after a failed task, deadline passing, cancelling dependent tasks |
| **Context** | Result cap, saved evidence | A context service: budget per specialist, selection, compression that keeps evidence ids, freshness and origin labels, no mixing between companies |
| **Memory** | Saved sessions and findings | Recall of earlier findings as pointers that are re-checked against current facts |
| **Approvals** | Approval per tool call | Bind to exact inputs, target and version; any change needs a fresh approval; one policy table |
| **Untrusted text** | Planted-text guard and injection tests | Mark report text as untrusted through the whole run, so it cannot trigger a write |

**Known gap to fix here:** an earlier evaluation saw write tools run on read-only questions without approval. Confirm whether this still happens, then close it.

**Threat model.** E5's design includes a written threat model, reviewed when a tool, provider or MCP server is added. Each threat has an owner, a control and a test:

| Threat | Required control |
|---|---|
| Instructions hidden in a retrieved document | Report text stays marked untrusted for the whole run and can never cause a write |
| Unauthorised tool call | The guard checks every call against the trusted run context |
| Malicious or wrong tool output | Shape, size and meaning checks; output is data, never instructions |
| Leak between users, or between research sessions | Owner and session come from the server and are checked on every read |
| Evidence mixed between companies | Every item carries its company; a claim may cite only evidence for the company it is about |
| Permission removed during a run | Checked again before each tool call and before resuming |
| Unauthorised background work | Queue messages carry ids, not authority; the worker loads and checks the owner |
| Unsafe report or export | Generated content is escaped; exports are checked like any other access |
| Secrets in logs, traces, checkpoints or queues | Redaction at the source, with an automatic search test |

**The model never supplies identity or permission.** User, session, scope and approvals come from the server. If the model sends such a value, it is ignored or refused.

**Context scopes**

| Scope | Holds | Lives for |
|---|---|---|
| Run | Question, plan, budgets, allowed companies and reports | One Agent run |
| Specialist | Only what its task needs, with its own budget | One Agent task |
| Research session | Saved Findings, as references | The session |
| Domain knowledge | Metric definitions, concepts, accounting rules; versioned and read only | Until a new version |

- **Selection:** evidence is chosen for the task and the choice is recorded.
- **Compression:** keeps evidence ids, company, period, basis, unit, Report version and source. Figures are kept exactly or fetched again, never paraphrased.
- **Freshness:** each item shows when it was read and whether its source has changed since.
- **Several companies are allowed in one run.** The boundary is per item of evidence, not one company per run.
- **Overflow:** drop the least relevant items first and say so; if required evidence still does not fit, split the task or finish partially with the reason.
- **Recovery:** the full evidence stays stored, so anything compressed can be fetched again by id, including after a restart.

**Memory.** Findings are recalled as references, never as a second store of financial truth.
- A recalled figure is checked against the current fact before use.
- If the fact or Report version changed, the Finding is marked **stale**, with old and new values.
- Re-checking creates updated evidence links on a new version; the earlier Finding is preserved.

**Execution rules**
- One written table of allowed run state changes; anything else is refused and recorded.
- The tool ledger records intent before a write and result after it.
- Each write has a repeat-safety key. If the outcome is unknown, FDI checks the target first, then completes or retries; if it cannot tell, a person decides.
- Cancelling reaches specialists, tools and queued work. Deadlines are passed down, and no step may outlive its run.
- After a specialist fails: retry, re-plan or finish partially. Tasks that depended on it are cancelled with the reason; independent results are kept.
- An Approval covers one exact input, target and version. A change to any of them cancels it.

**Works with E17:** the guard and breakers treat each model provider as its own dependency, and the context service uses the chosen model's real context size.

**Order inside the epic:** guard and contract → durability tests → context service → breakers and coordination → approval policy.

**Done when**
- Every tool call passes one guard, proven by a test that lists every registered tool.
- Duplicate delivery or a killed worker never creates a second write.
- A 25-step, five-company run survives a worker kill without repeating finished work.
- Compressed context keeps 100% of the evidence ids used by later claims.
- Malformed tool results, unauthorised access, context overflow and an open breaker join the failure matrix.
- Agent quality scores do not drop, and tokens per research run are reported before and after.
- Every row of the threat model has a passing test.
- Failure tests also cover: permission removed mid-run; malformed structured output from the model; a tool result with a valid shape but wrong meaning; a worker lost after an external call succeeded; a worker lost before a write commits; compression that would drop provenance; one specialist failing while others succeed; several companies in one run.
- An unknown write outcome is resolved without a second write in every tested case.
- A recalled Finding with a changed fact is shown as stale, never as current.
- **Workflow:** W1 completes for one company, and an explanation across several companies (W3) keeps each company's evidence separate.

### E6. Metrics, history and peer research
**Goal:** an analyst compares companies over several years without reading a chat answer.

**Exists:** 13 metrics, like-for-like rules, private company lists (Workspaces), comparison tables inside chat.

**Scope**
- Metrics: ROCE, free cash flow, cash conversion, interest cover, working capital days, asset turnover, net debt, multi-year growth. Each has a definition, formula, version and sector limits.
- Metric explorer: definition, trend, inputs and sources.
- History over 5-10 years, showing restated values and breaks in comparability.
- Peer groups: private groups plus suggested ones by sector; Workspaces act as watchlists.
- Peer page: many metrics, companies and years at once, with charts, medians, ranks and spreadsheet export.
- "Explain this": a run that explains a selected difference with evidence.
- Save a comparison as a Finding in a research session.

**Metric calculation contract.** This extends today's catalogue, where a metric is already defined as data with a formula, inputs and unit. Every metric defines:

| Part | What it states |
|---|---|
| Name and business meaning | What it measures and why an analyst uses it |
| Formula and version | Any change of meaning creates a new version |
| Numerator and denominator | Terms and signs |
| Required concepts | Including any fallback, and which one was used |
| Input provenance | Link from each input to its accepted fact and source |
| Currency and unit | What is expected and what is returned |
| Reporting basis | One basis for all inputs |
| Period | Point in time, one year, average, growth or trailing twelve months |
| Sector applicability | Where it applies, and `not_applicable` elsewhere |
| Missing inputs | Which missing input gives `not_computable`, and how a printed nil is treated |
| Comparability | What must match before two results are compared |
| Rounding and precision | Calculate exactly; round only for display |
| Tests | Fixtures and expected values worked out by hand |

**Calculation rules**
- **Average or closing balance:** stated in the metric and its name. An average with no opening balance is `not_computable`; it does not fall back to closing.
- **Annual or trailing twelve months:** separate metrics. Trailing metrics wait for quarterly figures (E14).
- **Growth from a negative or zero base:** no percentage. Show both values and the absolute change, with the reason.
- **Zero denominator:** `not_computable`, as today.
- **Missing periods:** multi-year growth needs both end years and shows any gap between them.
- **Different year ends:** judged by the comparability rule, with the dates shown.
- **Restated history:** the result says which values were used, as first reported or restated. Today any restated input makes a comparison `not_comparable`; D13 decides how to relax that safely.
- **Currency:** follows the data contract and D14.
- **Dependencies:** metrics built on other metrics form a graph with no loops. A changed fact or formula recalculates exactly what depends on it.

**Statuses.** `not_computable` and `not_comparable` exist on metrics today. `not_applicable` is new. `not_verified` exists for Findings and answers; a metric using unaccepted inputs reuses it rather than adding another name. All calculation stays in application code, never in the model.

**Metric explorer.** For each metric: what it measures, why it is useful, formula, limits, source values and calculation history (value, formula version, inputs and time).

**Historical analysis**
- 5-10 years where Reports exist, with missing years, restated years and changes of definition marked.
- A history uses one formula version throughout. Older versions remain available, so a saved result can be rebuilt.
- When a fact changes, affected values are marked out of date and recalculated. Saved comparisons keep their original values and show that newer ones exist.

**Peer research**
- Create, edit, copy and delete private peer groups. Sector suggestions explain why each company is suggested; the analyst decides.
- Period and basis are checked for each cell before ranking.
- Medians and ranks state how many companies were counted and which were left out. No median is shown below a minimum number, set in the design.
- Outliers are marked, never removed automatically. The analyst may exclude one, and the exclusion is recorded.
- Tables, charts and spreadsheet export all show the same values, states and sources.
- **Companies with missing data are never silently dropped.**
- Saving as a Finding keeps the peers, years, basis, exclusions and formula versions. A Research session belongs to one Company today, so the design must settle how a multi-company comparison is saved.

**"Explain this difference"** shows, in order: the compared values; formula and inputs; the evidence; possible explanations; counter-evidence; what is unknown; and whether each explanation is **verified** (the Report says so) or **interpretive**.

**Quality bar**
- Units, basis, currency and year ends are checked for every cell.
- Banks and insurers are blocked from metrics that don't apply to them.

**Done when**
- An analyst compares five companies over three years, opens any figure's source, asks why and saves the result, all in one browser test.
- Every metric is checked against hand-calculated values.
- The page needs no model call and opens in under 2 seconds for 5 companies, 3 years and 15 metrics. (Proposed target.)
- Every metric in the catalogue has a complete contract, and a test fails if any part is missing.
- Tests cover each calculation rule above, including a negative base, a missing opening balance and a restated input.
- Changing one fact recalculates every dependent metric and nothing else.
- A saved comparison is rebuilt with identical values after its facts change.
- An explanation never presents an interpretation as verified.
- **Workflows:** W2 and W3, tested in the browser and with design partners.

### E7. Statement intelligence and earnings quality
**Goal:** show what deserves an analyst's attention, with proof.

**Exists:** a small rule engine without live results, plus document checks for balance, profit and cash flow.

**Scope**
- **Reconciliation:** assets equal liabilities plus equity; cash movement matches cash balances; opening matches closing; totals match their parts; last year's figure matches this year's comparative.
- **Warning signs:** profit up while operating cash falls; receivables or inventory growing faster than sales; debt up while profit falls; interest rising on lower debt; large related-party or contingent items.
- **Analyses:** earnings quality, working capital, cash conversion, debt sustainability, capital allocation, profitability, related-party exposure.
- **Investigation agent:** starts from a triggered rule, reads the relevant notes, then reports likely explanations, counter-evidence and what remains unknown.
- Review: an analyst can confirm, dismiss with a reason or save a signal.

**Rule contract.** Every rule, whether a reconciliation or a warning sign, defines:
- identifier and version; business reason; severity;
- input concepts, formula or threshold, and required periods;
- sectors where it applies;
- the evidence it must show and the output it produces;
- known false positives and how they are handled;
- when it is suppressed, for example after a merger, in a short financial year or when inputs are not accepted.

**Three things kept separate**

| Kind | Raised by | Shown as |
|---|---|---|
| 1. Extraction or data-quality error | Failed reconciliation or acceptance check | A data problem for review; it blocks kinds 2 and 3 on those figures |
| 2. Financial anomaly | A versioned rule on accepted figures | A signal with inputs and threshold |
| 3. Investigative interpretation | The agent, starting from a kind 2 signal | An explanation labelled as interpretation |

The agent investigates a triggered rule. It never creates the first signal or changes its severity.

**Each signal shows:** inputs, threshold, source evidence, explanation, counter-evidence and unresolved questions.

**Improving the rules**
- Thresholds are calibrated on reviewed Reports, by sector where the data supports it, and the reasoning is recorded.
- A new rule version runs beside the old one before replacing it. Old signals keep their version.
- Signal history by company and year: new, repeated, resolved.
- Analysts confirm or dismiss with a reason. Feedback informs the next version; it never changes a rule automatically.

**Quality bar**
- Rules decide what is flagged; the agent only investigates.
- Extraction errors and real business signals are reported separately.
- Rounding tolerance follows the report's own unit.

**Done when**
- All rules run on every loaded report, with stored results.
- Precision is measured on a hand-reviewed set, including healthy companies that should trigger nothing.
- "Is profit supported by cash?" returns a full cited answer for at least five companies.
- Wording never claims fraud or wrongdoing.
- Every rule has a complete contract and tests that trigger it, do not trigger it and suppress it.
- Precision **and recall** are reported for each rule, with the number of cases behind them; healthy companies are included.
- No signal is raised from a figure that was not accepted.
- No agent output exists without a triggered rule behind it, proven by test.
- **Workflow:** W4, from signal to a recorded decision.

### E17. Model providers and bring your own key
**Goal:** choose which provider and model does each kind of work, using your own API key, without weakening accuracy, privacy or cost control.

**Exists:** the prompt and model registry (ADR-0025): one versioned model setting for each kind of call, with evaluation, approval, rollback, test call and prices. Retries, usage records and traces are shared by all model calls.

**Missing:** three separate clients are built directly on Azure OpenAI; endpoint and key come only from server settings; error handling and the price list know only OpenAI-style models; nothing encrypts a stored key.

**Not changing:** OCR stays on Azure Document Intelligence. Search embeddings stay on the local model, because changing them means re-indexing every report.

**Stage 1: provider layer, set up by an admin**
- One model interface behind the three existing clients, covering messages, tool calls, JSON replies, token counts, errors and retry hints.
- Provider connections: name, provider, endpoint, encrypted key, allowed models, status and last check. The registry's model setting points to a connection.
- First providers: Azure OpenAI, OpenAI, Anthropic and Google Gemini, plus one "OpenAI-compatible" type for gateways and local models (D11).
- A capability check when a model is added: tool calling, required tool use, JSON replies, context size, temperature support. A model is offered only for work it can do.
- Prices per connection and model, entered or confirmed by the admin. A model with no price cannot go live.
- Settings screen: add, test, replace, disable and remove a connection; choose a model for each kind of work.

**Stage 2: personal keys**
- A user adds their own key and picks from the qualified models for **their own research runs and reports**.
- Shared work (reading reports, extraction, field mapping) always uses the admin's approved models, because its results are shared by everyone.
- Spend on a personal key is recorded separately, with the user's own limit; it does not use up FDI's daily allowance.
- The user sees which provider will receive report text and their questions before the key is switched on.

**Stage 3: resilience and choice**
- An approved backup model for each kind of work. Switching is recorded and shown, never silent, and never moves from a personal key to FDI's key or the reverse without permission.
- A comparison page: accuracy, citations, time and cost for each model on FDI's own benchmark.

**Provider privacy and consent**
- Each provider entry records its data-retention policy, use of data for training, region and data residency, the source of that information and the date it was checked. "Unknown" is shown as unknown.
- Before a user's text first goes to a provider, they see what is sent, to whom, where and how long it is kept, and they agree. Consent is recorded by provider and policy version, can be withdrawn, and is asked for again when terms change.
- **Adding a key is not consent.** A personal key never silently allows data to be sent.
- Admins can limit the allowed providers and regions. D16 sets the minimum terms.

**Compatibility**
- Checked for each model: context size, structured output, tool calling (including required and parallel calls), token reporting and temperature. Provider differences stay inside the adapter.
- A request that does not fit the model's context is refused or reduced by E5's context rules before it is sent, never cut off silently.
- Checks run again on a schedule and when a provider changes a model.
- **Retired models:** the admin is warned ahead of the date, a replacement must pass evaluation, and saved work keeps the old model's name.

**Key lifecycle**
- Rotation: a new key is tested, takes over, then the old one is removed, without stopping work.
- Revocation is immediate, including for workers with a cached connection.

**Outages and cost**
- An outage opens that provider's breaker, shows a clear state and uses only an approved backup.
- Tokens are recorded as the provider reports them, including cached and reasoning tokens. If a provider reports none, the count is an estimate and is marked as one.
- Cost is attributed to run, task, kind of work, provider, model and key owner.
- Caches are separate by provider, connection and model. Personal results are also separate by user.

**Custom endpoint security**
- Encrypted connections only, except admin-approved local addresses.
- Resolve the name and refuse private, loopback, link-local and cloud-metadata addresses, for both IPv4 and IPv6.
- Connect to the address that was checked, and check again on each new connection, so a name cannot be switched afterwards (DNS rebinding).
- Redirects are off by default. If one is allowed, it passes the same checks and the key is never sent to another host.
- Local addresses are admin only, from an explicit list.
- Keys and endpoint replies are removed from error messages.

**Quality bar**
- **Keys:** encrypted at rest with a master key held outside the database; never returned by the API after saving; absent from logs, traces, errors, queue messages, checkpoints and exports; replaceable and removable at once.
- **Endpoints:** custom addresses are checked so a user cannot point FDI at its internal network. Local addresses are for admins only.
- **Qualified before use:** a model must pass FDI's evaluation for that kind of work before it can go live. Personal keys unlock qualified models only, unless the user turns on a clearly labelled "unverified model" option.
- **Same rules for every model:** calculations, claim checking, approvals and planted-text protection stay in FDI's code.
- **Reproducible:** each run is pinned to a provider, connection and model; saved results never store the key.
- **Cache safety:** stored results are keyed by provider and model. Today extraction uses only the deployment name, so two providers using the same name could share results by mistake.

**Done when**
- The same contract tests pass for every supported provider, including tool calls, malformed JSON, rate limits, timeouts, blocked content and an invalid key.
- With the existing Azure setup, scores, stored-result keys and costs are unchanged after the provider layer goes in.
- At least one non-Azure model passes the evaluation and completes a cited peer question.
- A search of the database, logs, traces and queues after a full run finds no key.
- Removing a key stops new calls at once, and a run in progress ends with a clear reason.
- One user can never use, see or infer another user's key.
- No request leaves for a provider without recorded consent, proven for screens, workers and MCP.
- Private addresses, DNS rebinding, redirects and key leakage are each blocked in tests.
- Rotating a key interrupts no run.
- Recorded tokens and cost match the provider's own usage report within a tolerance set in the design.
- **Workflow:** W1 completed on a personal key, with its cost shown separately.

---

## Phase 2: The research product

### E8. Management, risk and commitment research
**Goal:** turn the written parts of reports into evidence that can be followed over years.

**Scope**
- Structured items, each quoted and cited: guidance, risks, audit qualifications and emphasis of matter, related-party transactions, segments, capital spending plans, contingent liabilities, governance.
- Year-on-year changes: new, removed or reworded risks; changed audit language.
- **Commitments against actuals:** statement, source, expected period, status (open, achieved, delayed, abandoned, unclear), supporting evidence, last checked period.
- Status changes proposed by the agent and confirmed by a person; history is kept.
- A timeline page for each company.

**Management Guidance versus Actual Performance.** This is a separate capability from commitment tracking.
- **Guidance** is quantitative: "revenue growth of 10-12% in FY2026-27".
- A **commitment** is qualitative: "we will complete the new plant". It keeps the statuses listed above.

A statement holding both becomes two linked items.

| Guidance field | Notes |
|---|---|
| Company; metric or business subject | Linked to an E6 metric or a concept where one fits |
| Guidance statement | Exact original text |
| Target or range | Only if stated; words such as "double-digit" are kept as text, not turned into a number |
| Currency and unit; target period | As stated |
| Original Report, version and location; statement date | Required |
| Guidance status | Proposed: open, changed, withdrawn, due, judged, cannot be judged |
| Actual value and its source | An accepted fact or metric, never prose |
| Variance | Calculated in code, against the range where one was given |
| Analyst review status | Proposed, confirmed or rejected |

- **Changes and withdrawals** are linked in order. The original target is never overwritten, and only an explicit statement counts as withdrawal.
- **Matching** needs the same subject, basis, period and unit. Otherwise the result is "cannot be judged", with the reason.
- **Historical accuracy** covers confirmed items only and always shows how many. It describes the record; it is not a score of management's honesty.
- The main source today is annual reports. Results calls and presentations would need a decision on new source types.

**Structured research items.** Each keeps its original text, Report version and location.

| Item | Must capture |
|---|---|
| Management commentary | Topic, stated reason, linked figures |
| Risk disclosures | Risk, stated mitigation, change from last year |
| Audit qualifications | Type, affected area, stated amount |
| Emphasis of matter | Matter and linked note; not treated as a qualification |
| Related-party transactions | Party, relationship, nature, amount, balance |
| Segments | Revenue, result, assets; changes in definition mark a break |
| Capital expenditure | Plan, amount, project, progress |
| Contingent liabilities | Nature, amount, status, change |
| Governance | Board and committee changes, attendance, stated non-compliance |
| Auditor changes | Old and new auditor, date, stated reason |

As before, a missing later mention means **unclear**, never abandoned or withdrawn.

**Quality bar**
- Vague ambition is separated from a specific commitment.
- "Not mentioned again" becomes **unclear**, never "abandoned".
- Segment figures come from facts, not from prose.

**Done when**
- Precision and recall are measured per item type on hand-labelled reports from at least three companies.
- Commitments are followed across three or more years for at least two companies.
- Every item and status opens its original text.
- Guidance is measured separately from commitments: extraction precision and recall, and correct matching to actuals.
- No guidance item without a stated number receives a numeric target or variance.
- Changed and withdrawn guidance keeps its full history in tests.
- **Workflow:** W5 for at least two companies, with every target judged or explained.

### E9. Research reports and snapshots
**Goal:** a professional report that can be reproduced and explained months later.

**Exists:** reports built only from verified Findings, 5 report kinds, Markdown and HTML export, saved evidence text.

**Scope**
- Templates: company initiation, annual performance, statement analysis, peer comparison, earnings quality, risk, due diligence.
- Sections: summary, business, performance, trends, peers, commentary, risks, findings, sources.
- Edit, review and approve, with analyst text clearly separate from generated text.
- **Frozen snapshot:** report versions, fact values, field schema, metric versions, prompt, provider and model versions, evidence and time.
- **Change detection:** when a report is replaced or a figure restated, show which conclusions are affected and offer a new version. The old one never changes.
- Word and PDF export with sources and method.

**Snapshot contract.** Every Research report version stores or permanently points to:

| Group | Recorded |
|---|---|
| Sources | Report versions, fact versions, field schema versions |
| Calculations | Metric formula versions, inputs and results |
| Support | Evidence snapshots and each Claim's verification status |
| Generation | Prompt versions, model provider, model version, generation time |
| Presentation | Template version |
| People | Analyst changes, reviewer, approval time |

Rebuilding a version means showing the same figures, text and sources from these records. It does not mean the model would write the same words again.

**Editing contract**
- Every block is marked **AI-generated**, **AI-generated and edited** or **analyst-written**.
- Findings and sections can be edited; the previous text is kept.
- Citations stay attached when text moves. Deleting a cited sentence never deletes its evidence.
- Changing a figure or statement returns that Claim to not verified until it is checked again.
- The check finds figures and statements with no support. The analyst can fix, remove or label them as their own view. D15 decides whether labelled statements may appear in an approved report.
- States: draft → in review → approved. Editing an approved report creates a new version.
- **Manual editing never silently removes provenance.**

**Change detection.** When a fact, Report version or extraction result changes, FDI finds the affected metrics, Findings and report sections, marks them and offers a new version. Earlier versions and their snapshots never change.

**Research session lifecycle.** Create → investigate → save Findings → extend later → write reports → archive or delete. Before deletion, FDI shows which reports rely on the session. Approved reports keep their own snapshot; the design settles retention and deletion rules.

**Export**
- PDF and Word are new. Markdown and HTML exist and stay supported.
- Every format keeps citations, tables, charts, data states and analyst or AI labels.
- Export needs the same permission as reading the report, and is audited.
- Each file carries its version, date, sources and method, so it can be traced back to its snapshot.

**Done when**
- An old report renders the same figures after its source data changes.
- A changed source figure flags every affected report, and no unaffected one, in tests.
- No unsupported figure appears in any generated report in the test set.
- Every snapshot field is present for every approved report, and a test fails if one is missing.
- Editing a figure always returns its Claim to not verified.
- The same report in every format has the same figures and citations, checked automatically.
- **Workflow:** W6, from session to approved export.

### E10. Financial screener
**Goal:** "Revenue growth above 15%, positive operating cash flow, debt to equity below 0.5" returns a correct list.

**Scope**
- Typed filters over stored metrics: ranges, multi-year conditions, sector, basis, ranking.
- Plain-language entry that becomes **visible, editable filters** before running.
- Results in three groups: passes, fails, **cannot be judged** with the reason.
- Saved screens; send results to a peer group or research session.
- Stored metric values that refresh when facts change.

**Start when** roughly 30 or more companies are loaded. Below that, the peer page serves better.

**More depth**
- **Conditions over time:** "in each of the last three years", "in at least two of three", "improved since last year", or against the company's own average.
- **Sector filters**, with `not_applicable` handled apart from missing data.
- **Basis:** every screen states standalone or consolidated. Falling back to the other basis is a visible choice, never automatic.
- **Explanations:** each company shows every condition, its value, the threshold and the result, and opens the sources. A company that cannot be judged shows which input is missing and why.
- **Saved screens are versioned.** A saved result keeps its filters, formula versions and data date.
- **After facts change,** a saved result is marked out of date. Refreshing shows who entered, who left and why.
- **Export and research:** export includes conditions, states and data date; results can start a peer group or Research session.

**The model only translates language into filters.** Code decides every result. An unclear phrase such as "cheap" or "strong" leads to a question.

**Done when**
- Results match a separate calculation for every test screen.
- Companies with missing data are never silently dropped.
- Plain-language requests become the right filters on a fixed test set, or ask a question.
- Every result, including "cannot be judged", can be explained condition by condition.
- Running the same saved filters on the same data gives the same result, with no model call.
- **Workflow:** W3, starting from a screen and ending in a saved comparison.

---

## Phase 3: Operate and extend

### E11. Agent operations console and metrics
**Goal:** an operator can see what a run did, why it stopped and what it cost, without reading the database.

**Exists:** Langfuse traces, Sentry, tracing, an audit log, activity for each run.

**Scope**
- Run timeline: plan, specialists, tools, model calls, budgets used, retries, checkpoints, approvals, verification.
- Actions: cancel, resume, replay a failed report step; all audited and admin only.
- Metrics for runs, recoveries, provider failures and switches, tool failures, time, tokens, exhausted budgets, approval wait, supported and unsupported claims, queue depth, breaker state.
- Alerts with a written response for each.
- Prometheus and Grafana for metrics the current tools cannot provide. Loki, Tempo and cAdvisor only if a named gap remains.

**What the operator needs**

| Area | Requirement |
|---|---|
| Correlation | Move from run to trace to logs, and back, with one id |
| Attribution | Provider, model and version for every call; cost by run, tool and model |
| Timeline | Every step with its time, wait, retry and result |
| Health | Dependencies, queues, workers, breaker state and recoveries in progress |
| Decisions | Permission refusals and Approvals, with the rule applied |
| Quality | Evaluation results beside the versions that produced them |
| Alerts | Acknowledge, assign, note and close |

**Runbooks.** Each major alert has one: what it means, user impact, first checks, safe actions, when to escalate. At least: provider down, queue backing up, worker lost, breaker open, spending limit near, rising failure rate, stuck work, failed backup.

**Operator access.** Operating FDI is a separate permission from being an analyst. Operators see run structure, timing and cost by default. Reading a user's private questions or research needs a separate, audited permission. Every operator action is audited.

No new monitoring dependency is added without a named gap that current tools cannot fill.

**Quality bar:** no run, company, user or prompt text in metric labels.

**Done when**
- For each scenario in the failure matrix, an operator can find the cause from the console alone.
- One id links the run, trace, logs and cost.
- Each major alert is triggered in a drill and resolved using only its runbook.
- An analyst cannot reach any operator page or action, and an operator cannot read private research by default.
- Costs in the console match the usage records.

### E12. MCP and external tools
**Goal:** other AI tools can use FDI safely, and FDI can use outside data safely.

**Scope**
- **Server first, read only:** financial facts, documents, analytics, knowledge search. Research actions follow; filing tools arrive with E14. All are thin layers over existing services and use the E5 guard. Start with one server and grouped tools; split it only if needed.
- User sign-in, scoped access, limits and audit for every call.
- **Gateway:** approved server list, isolated credentials, permission mapping, schema pinning, output checks, limits, health. A newly found tool is off until approved.
- **One external provider.** Its data is labelled external and never overwrites report facts.
- **A2A:** a written decision only, until a separately run agent needs it.

**Two directions, designed and delivered separately**

| Topic | FDI as MCP server: outside AI clients use FDI | FDI as MCP client: FDI uses approved outside servers |
|---|---|---|
| Authentication | The user signs in; no shared key | FDI's own credential for each server |
| Authorisation | Same decisions as the screen and API | An approved server and tool list, by specialist |
| Schema versions | Published and versioned; breaking changes announced | Pinned; a changed schema switches the tool off |
| Protocol and transport | Supported versions stated and tested | Checked when connecting; unsupported ones refused |
| Tool discovery | Only tools the user may use | Found tools stay **disabled until approved** |
| Approval | First version is read only | First version is read only; an admin approves each tool |
| Credentials | Short-lived, scoped, revocable | Separate for each server; never shown to the model or other servers |
| Output checks | Same states and evidence as the API | Shape, size and meaning; treated as untrusted text |
| Result limits | Page and size limits | Size and time limits |
| Rate limits | By user and client | By server, with a spending limit where it costs money |
| Audit | Every call | Every call, with server and tool version |
| Failure isolation | A slow client cannot affect the product | A breaker for each server |
| Health | Shown in E11 | Shown in E11 |

**External data.** Each item records provider, server, tool and version, time fetched, licence terms and its original identifier. It is labelled external everywhere, never silently replaces a figure from a company's Report, and does not enter the fact store. A difference is shown as a difference.

**A2A** stays a written future decision only.

**Done when**
- An outside MCP client answers a cited peer question using FDI.
- FDI's page and the MCP tool return identical figures.
- A malicious or unavailable server cannot affect other tools, proven by tests.
- Both directions pass the permission, schema-change, limit and failure tests in the table.
- A figure through MCP carries the same state, reasons and evidence as on screen.
- Removing a user's access stops their MCP client at once.
- **Workflow:** W3 completed from an outside MCP client.

### E13. Analyst copilot
**Goal:** "Open Tata Motors, compare margins over five years and draft a note" works across the product.

**Scope**
- Typed application actions: open, filter, compare, chart, save, draft. It never clicks around the page.
- Shows its plan and progress; can be stopped or corrected midway; asks before consequential steps.
- Knows the current page, company and selection.
- Charts and tables built from verified figures only.
- Voice last: speech to text, with a confirmation of companies, years and amounts.

**Actions.** Each is typed, versioned and calls the same service as the matching button: open company, select period, filter, compare, generate chart, investigate, save Finding, draft report, export. Screen-coordinate clicking and free control of the page are ruled out.

**Action lifecycle:** understand → preview (what, on which company and period) → confirm where required → run with progress → result, with a link and an undo where possible.
- The user can interrupt, cancel or correct at any point. A correction changes the remaining steps and keeps finished work.
- The copilot receives page, company, period, basis and selection from the application, and shows what it is using.
- If the page changes midway, it checks the target again before acting.
- Permission checks and Approvals are identical to normal screen actions.

**Voice.** This is another way to send the same actions, on the same runtime. It is not a separate assistant.
- Speech to text first; reading answers aloud is optional and off by default.
- The voice session keeps the current company, period and last question, and shows them on screen.
- Unclear companies and periods lead to a question ("Tata Motors or Tata Steel?"). Amounts are shown and read back.
- Each request is classed as read or write. Consequential actions need explicit confirmation on screen or a clear spoken yes; silence is never consent.
- On a poor transcript, it shows what it heard and lets the user edit or repeat.
- Everything works by text and keyboard, with captions for spoken output.
- Audio goes to a provider only after consent, under E17's rules, and is not kept by default.

**Done when**
- At least 20 multi-step requests are scored for right action, right target and right result.
- Every action has the same permission check as its button.
- No write happens without the approval its policy requires.
- Interrupting, cancelling and correcting are tested at every stage of the lifecycle.
- Voice: company, period and amount errors are measured on a fixed set that includes Indian company names and lakh/crore amounts.
- Every voice task can be completed by text alone.
- **Workflows:** W1, W3 and W6, each completed through the copilot.

---

## Phase 4: Proactive and collaborative

### E14. Filing monitoring and alerts
**Goal:** a followed company publishes a filing, and the analyst learns what changed.

**Scope**
- A source check first: terms, permitted access, rate limits and storage rights for BSE, NSE, SEBI and company sites.
- Flow: detect → match company → check type and period → process → extract → compare → find material changes → alert.
- Duplicate and revised filings; quarterly results as a separate report type, never mixed with annual figures.
- Follow lists, alert thresholds, in-app alerts, then email digests.
- Links to E9 (affected reports) and E8 (commitments).
- Automatic processing only within a spending limit.

**Monitoring lifecycle.** Scheduled → checked → found or nothing new → matched → processed → compared → alerted → handled. Every check is recorded, so "nothing new" differs from "could not check".

**Filing revisions**
- Each filing has a history: original, revised, superseded, withdrawn. Only the current version feeds facts; earlier ones stay openable.
- The same document from two sources is one filing. If the sources differ, both are kept and flagged.
- When a filing is superseded, FDI lists the affected facts, signals, guidance, Findings and Research reports. It does not change saved research.
- Annual and quarterly figures are separate period types, and unaudited quarterly figures are labelled.

**Reliability**
- Processing uses E2's retries, holding area and replay. A failed filing is visible and can be retried.
- Alerts have a delivery state: pending, sent, failed, read, handled. A failed delivery is retried without a duplicate.
- **Missed filings** are measured by regular comparison with a separately checked list. **False alerts** are measured from analyst dismissals.

**Latency targets are set only after** source access and running cost are known (D5, D6). None is proposed yet. No source is connected before its legal and terms review.

**Done when**
- New filings are found within an agreed delay, with misses and false alerts measured over a trial period.
- The same filing never costs or alerts twice.
- Every alert opens its evidence.
- A revised filing supersedes the original and lists exactly the affected research in tests.
- An outage at a source is reported as "could not check" and caught up afterwards.
- **Workflow:** W7 over a trial period with real follow lists.

### E15. Sharing, teams and enterprise access
**Goal:** collaborate on private research while public company data stays shared.

**Settled principle:** public companies, reports and facts are shared. Research belongs to a person and can be shared explicitly. A Workspace remains a private company list and never controls access. A shared space is a **Research project**.

**Scope, in stages**
1. Share a research session or report with named people, as viewer or editor; comments and notes.
2. Research projects with members, tasks and an activity history.
3. Organisations, roles, service keys, usage limits, and shared provider connections for an organisation (building on E17). **Only when a real customer needs it.**

Private document uploads are a separate decision: they need isolation in facts, search, caches and answers.

**Boundary, unchanged:** public companies and their data stay shared; Research has an owner; Workspaces never grant access; a Research project has explicit members.

**Proposed permission matrix** (confirm in the design)

| Action | Owner | Editor | Viewer | Project admin | System admin |
|---|---|---|---|---|---|
| Read shared research | Yes | Yes | Yes | Yes | Not by default |
| Comment | Yes | Yes | Yes | Yes | No |
| Edit findings and drafts | Yes | Yes | No | Yes | No |
| Run agents in the shared space | Yes | Yes | No | Yes | No |
| Approve a report | Yes | No | No | Yes | No |
| Export | Yes | Yes | Owner decides | Yes | No |
| Invite, change or remove members | Yes | No | No | Yes | No |
| Delete or transfer | Yes | No | No | No | Only by an audited process |
| Manage accounts and system settings | No | No | No | No | Yes |

"Owner" is the owner of the session, report or project. A system admin runs FDI; that role does not include reading private research.

- **Invitations:** sent, accepted, declined, expired, withdrawn. Until accepted, they reveal nothing beyond the invitation.
- **Revoking access** takes effect on the next request, stops that person's running work in the shared space, and closes exports, API and MCP access. Files already downloaded cannot be recalled, and the screen says so.
- **Shared sessions:** the owner can stop sharing, transfer or archive. The design settles what happens when an owner's account closes.
- **Comments and annotations** attach to a Finding, a figure or report text, and stay with that version.
- **Project history** shows who changed what.
- **Agents** act with the permissions of the person who started them. Their spend counts against that person unless a project limit is set.
- **API and MCP** use the same decision, never a copy of it.

**Private uploads remain a separate decision.** Screen permissions alone cannot provide them. They need isolation in database records, search indexes, retrieval caches, evidence, answers, background tasks and exports.

Organisation administration and service keys stay conditional on actual customer demand.

**Done when**
- One central rule decides access; tests cover every private resource, including agents, exports and MCP.
- Someone without access gets the same answer as for something that doesn't exist.
- Every cell of the permission matrix is tested through the screen API, workers, agents, exports and MCP.
- Access removed during a run stops it before its next read.
- **Workflow:** W6 completed by an owner and an editor together.

### E16. Public benchmark and open-source launch
**Goal:** outsiders can judge, run and extend FDI.

**Scope**
- Three suites on top of the seven existing layers: **quality** (extraction, retrieval, arithmetic, comparison, planning, tool choice, whole tasks), **security** and **reliability**.
- Public method, answers, failures, model settings and costs, including weak results.
- Demo of a complete investigation; architecture guide; starter issues; a small sample setup that runs without paid services, using a local model through E17 and already-processed reports.
- Case studies: grounded research, durable tools, controlled tool use, MCP, long-report benchmarks, evaluation beyond accuracy, worker recovery.

**Completes the deployment profiles started in E1**
- **Hosted demonstration:** limits, spending cap, sample content and reset. Opening it to the public is a separate decision.
- **Production-oriented:** monitoring, alerts, tested backup and restore, upgrades with a way back, secret handling, capacity guidance and recovery targets, agreed with D6.
- **Reproducible evaluations:** one documented command for each suite, with fixed data, versions, settings, expected cost and expected variation.
- **Without paid services where feasible:** exploring processed sample Reports, facts, metrics, peers and saved research, with a local model for chat.
- **Unavoidable external dependency today:** reading a new Report needs Azure Document Intelligence, which is paid. Good model quality may also need a paid provider. Both are documented with measured costs.

**Done when**
- A person outside the project reproduces a published score.
- A contributor completes a starter issue using only the documents.
- Each profile's guide is tested on a clean environment, including upgrade and restore.
- The free sample setup completes W2 with no paid call.
- Published product claims come from recorded measurements, never from targets.

---

## Decisions and blockers

| # | Decision | Recommendation | Blocks |
|---|---|---|---|
| D1 | Licence. The repository is public but has none, so others have no clear right to use it | Apache-2.0. Choose AGPL if hosted copies should have to share their changes | E1, E16 |
| D2 | Money for loading reports. Rough estimate: INR 400 each, based on one TCS report and assumed prices | Approve one report, measure it, then set a budget per batch | E3, then E6, E7, E10 |
| D3 | Approve the cash flow field codes, which FDI wrote and the original taxonomy lacks | A short review session against three printed reports | E3, E6, E7 |
| D4 | Who keys and checks the correct answers from printed reports | You, or someone with accounting knowledge; FDI can prepare the sheets | E3, E7, E8 |
| D5 | Which filing sources may be used, and how | Legal and terms check first; no scraping before it | E14 |
| D6 | Where FDI runs all day. Monitoring can't depend on a laptop | Decide before Phase 4; nothing earlier needs it | E14, public E12 |
| D7 | What triggers team features | Two or more real users asking to share work | E15 |
| D8 | Limits on advice | Evidence and analysis only: no buy, sell or target price. Get advice on SEBI's research analyst rules before a commercial launch | E8, E9, E14 |
| D9 | Old epics: #16 needs a benchmark run (about INR 400); #124 needs a real prompt change (about INR 800) and admin approval | Do both early, as they give a clean baseline for E5 | Clean baseline, E17 |
| D10 | Who can add model keys | Both, in stages: admin connections first, then personal keys for a user's own research only. Shared report data always uses admin-approved models | E17 |
| D11 | Which providers come first | Azure OpenAI, OpenAI, Anthropic, Google Gemini and one OpenAI-compatible type. Each evaluated provider needs a key and a small test budget | E17 |
| D12 | Who the design partners are, and how many | Three to five analysts, starting with people you already know. Agree what may be recorded | Validation of E6 onwards; it does not block E1-E5 |
| D13 | May restated figures be compared? Today any restated input makes a comparison `not_comparable` | Allow it when both sides use the latest values, with a visible mark, plus an "as first reported" view. Needs a change to the "Comparable" definition | E3, E6 histories |
| D14 | Currency conversion: whether, when and from which rate source | Defer until a company reporting in another currency is loaded. Until then, such amounts are `not_comparable` | Cross-currency parts of E6 and E10 only |
| D15 | May an approved report contain an analyst's own statements without evidence? | Yes, if clearly labelled as the analyst's view. Unsupported figures are never allowed | E9 |
| D16 | Minimum data terms for a model provider | No training on submitted data, stated retention and stated region. Weaker terms only on a personal key with explicit consent | E17 |

## Coverage of the original research

| Idea | Epic |
|---|---|
| Watchlists, peer groups, comparison, history, metric explorer | E6 |
| Restatement tracking | E3, shown in E6 and E9 |
| Screening | E10 |
| Saved investigations | Exists; extended in E6 and E9 |
| Reconciliation, anomalies, earnings quality | E7 |
| Guidance, risk, audit, related parties, segments, capital spending, commitments | E8 |
| Reports, snapshots, reproducibility, change detection | E9 |
| Filing monitoring, notifications | E14 |
| Copilot, charts, voice | E13 |
| Tool runtime, guard, durability, context, memory, approvals, coordination, untrusted text | E5 |
| MCP servers, gateway, external provider, A2A | E12 |
| Model providers and own API keys (added 2026-12-31) | E17 |
| Analyst workflows and product validation | Cross-cutting section; shown in E3, E5-E10 and E12-E17 |
| Financial Data Quality Contract | Built in E3; used by E6, E7, E8, E9, E10 and E12 |
| Metric formula and calculation rules | E6 |
| Management guidance versus actuals | E8, using E6 metrics |
| Research session lifecycle | E9; recall in E5, sharing in E15 |
| Manual editing and citation preservation | E9 |
| Agent security threat model | E5; extended by E12 and E17; tested publicly in E16 |
| Voice interaction lifecycle | E13 |
| Model provider privacy and consent | E17 |
| MCP server and MCP client as separate directions | E12 |
| Deployment experience and profiles | E1 and E16 |
| Filing revision lifecycle | E14, with E9 change detection |
| Operations console, metrics | E11 |
| Quality, security and reliability benchmarks | Built in each epic; reliability in E2 and E5; published in E16 |
| Sharing, roles, organisations | E15 |
| Open-source positioning, demo, articles | E1, E16 |

**Deliberately not adopted**
- Moving the code into the proposed folder layout: ADR-0027 already sets one.
- A second tool registry, state machine or test framework.
- Microservices.
- Sending external email from agents, or any external transaction.

## Deliberately deferred

| Item | Until |
|---|---|
| Currency conversion | D14, and a company that reports in another currency |
| Trailing-twelve-month metrics | Quarterly figures arrive with E14 |
| Filing latency targets | Source access and cost are known (D5, D6) |
| Write actions through MCP | The read-only version has proved safe |
| A2A | A separately run agent needs it |
| Private uploads | A separate decision with full isolation |
| Organisations, service keys | A real customer needs them (D7) |
| Guidance from results calls and presentations | A decision on new source types |
| Reading new Reports without paid OCR | OCR is reconsidered; it stays on Azure for now |
