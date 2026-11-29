---
status: accepted
---

# Specialists that write, Research sessions that keep, and Research reports that cannot overstate

S8 (#37) registers the design's four remaining specialists -- Extraction, Analytics, Comparison and Reporting -- on S7's supervisor and tool registry (ADR-0011), and persists what an investigation produces: Research sessions, Findings, Evidence snapshots, saved Metric and comparison results, and Research reports. It decides how agents may write, how a resumed run avoids writing twice, and how a generated document is held to ADR-0012's rule.

## Decisions

- **Six specialists, one registry, one loop.**
  - **Permissions are per tool** (`fdi.pipeline.agent_registry`):
    - Extraction: schema and extraction tools over S3.
    - Analytics: the Metric catalogue, `calculate_metric`, Financial facts and Evidence.
    - Comparison: `compare`, facts, Company resolution and cross-document retrieval.
    - Reporting: its own session and its own report, and no retrieval tool.
  - **S7's stopgap is gone.** The Research agent no longer calls `calculate_metric`; Verification still recomputes Metrics to reconcile.
  - **One loop.** The tool-using specialists run the supervisor's existing task loop, each with its own prompt (versioned), tools and usage source.
  - **Reporting is deferred.** A reporting task in a plan always runs last, after the run's Findings are saved, and from them only.
- **Agents write -- within classes.**
  - `controlled_write` tools change the calling Invitee's own data: their own schema copy and draft, an Extraction run, their Research report.
  - A call is `consequential` -- and pauses the run for an S6 Approval -- when the tool always is, or when the tool's **gate** says this call is. Overwriting an Extracted value the Invitee accepted or corrected is consequential. So is an extraction above `FDI_AGENT_EXTRACTION_APPROVAL_CELLS` Field x Report cells (default 20), which gets an Approval that carries the count.
  - **The registry enforces it.** `ToolRegistry.call` refuses an unapproved gated call, so a prompt cannot route around an Approval.
- **Tool calls run in the superstep after the model turn that asked for them.**
  - The supervisor checkpoints the pending calls between the two supersteps.
  - A step paused for an Approval therefore re-runs the same calls when resumed. It never takes a fresh model turn that could ask for different ones.
  - New tasks are dispatched only after the calls, so a pause never dispatches twice.
  - The decision is read from the Approval row, as in ADR-0008.
- **Every agent write is idempotent by key** (design §13.3).
  - **`agent_write` (run, write key = step:call id):** a tool records what it created there, in the same transaction as the creation. A resumed step that repeats the call finds the Extraction run (and resumes it -- S3's `execute_run` already never pays twice), the schema Field, or the run's auto-created Research session.
  - **Findings** are unique per (session, run:task) or (session, message:id).
  - **Snapshots** are unique per (session, Evidence id).
  - **Metric results** are unique per (session, run, Metric, Company, year, basis), and **comparisons** per (session, run, call).
  - **A Research report** is unique per generating run. A ready report is never rewritten.
- **The Extraction agent never extracts.**
  - S3's engine does, for the pairs its planner says are missing or stale. Fresh values are reused, and a run that has nothing stale creates no Extraction run at all.
  - Field ids or tags are accepted, so the agent can name `CAPEXP`.
  - Values with status `needs_review` are surfaced, and the Agent task ends `needs_review`, rather than being presented as findings.
- **Comparisons are FDI's, not the model's** (`fdi.core.comparison`).
  - **Two modes.** Historical is one Company, with consecutive years judged. Peer is distinct Companies, each against the first.
  - **S5 decides comparability.** `comparability` judges every pair, plus the subjects' own bases and years.
  - **A missing value makes the pair `not_comparable`**, with the reason, and the Concept is listed under `needs_report_text`. That is the only time a comparison reaches for Report text.
  - **Changes are only for comparable pairs**: in the values' own unit, with the percentage computed from normalised amounts.
- **Research sessions keep what was verified, as it was.**
  - **What a Finding is.** A Finding is one task's Claims with a status derived from them: verified, partially verified or not verified.
  - **Snapshots.** Each cited Evidence is snapshotted -- its content, location and Report version as found -- because Evidence ids stay location-based (S4). A re-ingested Report does not silently change what a Finding rests on.
  - **Saving a Conversation** imports its answers' Claims (one Finding per answer) and attaches the Conversation. Every later answer in it saves into the session, and every later run starts from the session's verified Claims, the same way Conversation memory works.
- **A Research report is checked before it is saved** (`fdi.core.research_report`).
  - **The body is structured.** It has sections of paragraphs, tables built by FDI from verified figures (never by the model), numbered cited Claims with their snapshot locations, and a labelled "Not verified" list.
  - **`validate_body` enforces the rule.** Every figure must be the value of a verified Claim that the paragraph or table cites, every paragraph must cite one, and no heading may state an unverified figure.
  - **Saving goes through the rule.** The Reporting agent saves through `save_research_report`, which refuses a breaking body with the reasons. It gets one correction. After that, FDI saves its own deterministic body, which passes by construction. A report never fails for prose and never overstates.
  - **Exports.** Markdown and HTML (escaped) are rendered by pure code, stored in MinIO, and downloaded through the presigned-URL path. PDF export is out of scope.

## Considered Options

- **Specialists as separate graphs (sub-graphs per specialist).** Rejected: it adds a second checkpoint shape per specialist for no gain. The role is the prompt plus the tool permissions, and the loop is the same.
- **Letting the model call write tools freely and relying on the prompt to ask first.** Rejected: an Approval must be enforced where the write happens -- the registry -- or it is advice.
- **Re-running a pending tool step's model turn on resume.** Rejected: a different reply could bind an Approval to a call the Invitee never saw.
- **Free-text reports checked only for figures.** Rejected: without per-paragraph citations, "traceable to a verified Finding" cannot be checked, and tables written by the model would put arithmetic back in the prompt.

## Consequences

- **The database gains seven tables** (migration 0024) plus `agent_run.research_session_id`.
- `api_job.kind` admits `research_report`. Generating a report is admitted like `/ask`, through one admission path with the same limits.
- **Report generation** runs on the `fdi.agent` pool as the `research_report` graph. A separate reporting queue is S10's decision, made on measured load.
- **The supervisor's run result** gains `research_session_id`, `findings_saved` and `research_report_id`. `/ask`'s job body is unchanged.
