/** Run events -> the execution timeline an Invitee watches (S9, #38).
 *
 *  Pure: the same events always make the same timeline, so a reload that
 *  replays the stream from the start, or a reconnect that resumes it, draws
 *  exactly what was there before. Payloads are flat scalars by the backend's
 *  own rule (`fdi.modules.agents.domain.runtime.event`) -- never model reasoning, and
 *  tool arguments and results only as bounded structural summaries
 *  (ADR-0021) -- so nothing here can show private reasoning.
 *
 *  The Audit log's run drawer draws this timeline; the Research chat draws
 *  the same events as an inline activity block (lib/activity, #85). */

export interface TimelineEvent {
  /** The feed cursor: a run's `seq`, or a Conversation's `{run_id}:{seq}`. */
  id: string;
  run_id: string;
  seq: number;
  type: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export type TimelineKind =
  | "run"
  | "scope"
  | "plan"
  | "task"
  | "tool"
  | "evidence"
  | "approval"
  | "verification"
  | "saved"
  | "end";

export interface TimelineItem {
  key: string;
  run_id: string;
  kind: TimelineKind;
  /** Who did it: a specialist's name, or "FDI" for the runtime itself. */
  actor: string;
  title: string;
  detail: string | null;
  at: string;
  /** done / running / failed / waiting, for the glyph. */
  state: "done" | "running" | "failed" | "waiting";
  /** Set on an Approval request still awaiting a decision. */
  approval_id?: string;
}

const SPECIALISTS: Record<string, string> = {
  supervisor: "Supervisor",
  research: "Research agent",
  verification: "Verification agent",
  extraction: "Extraction agent",
  analytics: "Analytics agent",
  comparison: "Comparison agent",
  reporting: "Reporting agent",
  ask: "Research agent",
};

const TOOLS: Record<string, string> = {
  resolve_company: "Resolved the Company",
  search_company_documents: "Searched the Reports",
  search_document_sections: "Searched Report sections",
  search_financial_tables: "Searched financial tables",
  get_document_page: "Read a page",
  get_table_details: "Read a table",
  get_note_references: "Followed a note reference",
  inspect_evidence: "Inspected Evidence",
  get_financial_fact: "Looked up a Financial fact",
  calculate_metric: "Calculated a Metric",
  compare_concept_across_reports: "Compared across Reports",
  run_extraction: "Ran an extraction",
  search: "Searched the Reports",
};

export const specialistLabel = (id: unknown): string =>
  typeof id === "string" && id ? (SPECIALISTS[id] ?? humanise(id)) : "FDI";

export const toolLabel = (name: unknown): string =>
  typeof name === "string" && name ? (TOOLS[name] ?? humanise(name)) : "A tool";

function humanise(id: string): string {
  const words = id.replace(/[_.-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const str = (v: unknown) => (typeof v === "string" ? v : v == null ? "" : String(v));
const num = (v: unknown) => (typeof v === "number" ? v : Number(v) || 0);
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** Build the timeline. Tool start/complete pairs fold into one row; an
 *  Approval request is marked decided once its decision arrives; model
 *  steps (`agent.step`) are counted into the task they belong to rather
 *  than drawn one by one. */
export function buildTimeline(events: readonly TimelineEvent[]): TimelineItem[] {
  const items: TimelineItem[] = [];
  const openTools = new Map<string, TimelineItem>();
  const approvals = new Map<string, TimelineItem>();
  const tasks = new Map<string, TimelineItem>();

  for (const e of events) {
    const p = e.payload ?? {};
    const base = { run_id: e.run_id, at: e.created_at };
    const push = (item: Omit<TimelineItem, "run_id" | "at">) => {
      const full = { ...base, ...item };
      items.push(full);
      return full;
    };

    switch (e.type) {
      case "run.queued":
        push({ key: e.id, kind: "run", actor: "FDI", title: "Queued", detail: null, state: "done" });
        break;
      case "run.started":
        push({ key: e.id, kind: "run", actor: "FDI", title: "Started", detail: null, state: "done" });
        break;
      case "run.resumed":
        push({
          key: e.id,
          kind: "run",
          actor: "FDI",
          title: "Resumed from its last checkpoint",
          detail: null,
          state: "done",
        });
        break;
      case "scope.resolved": {
        const years = Array.isArray(p.fiscal_years) ? p.fiscal_years.map(str).join(", ") : "";
        const parts = [
          plural(num(p.reports), "Report"),
          years ? `Fiscal years ${years}` : null,
          p.basis ? `${str(p.basis)} basis` : null,
        ].filter(Boolean);
        push({
          key: e.id,
          kind: "scope",
          actor: "Supervisor",
          title: "Understood the question",
          detail: parts.join(" · "),
          state: "done",
        });
        break;
      }
      case "plan.created": {
        const who = Array.isArray(p.specialists) ? p.specialists.map(specialistLabel) : [];
        push({
          key: e.id,
          kind: "plan",
          actor: "Supervisor",
          title: `Planned ${plural(num(p.tasks), "task")}`,
          detail: who.length ? who.join(", ") : null,
          state: "done",
        });
        break;
      }
      case "task.started": {
        const item = push({
          key: e.id,
          kind: "task",
          actor: specialistLabel(p.specialist),
          title: "Started its task",
          detail: null,
          state: "running",
        });
        tasks.set(str(p.task_id), item);
        break;
      }
      case "task.completed": {
        const open = tasks.get(str(p.task_id));
        const status = str(p.status) || "completed";
        if (open) {
          open.state = status === "failed" ? "failed" : "done";
          open.title = status === "completed" ? "Finished its task" : `Task ${status.replace(/_/g, " ")}`;
        } else {
          push({
            key: e.id,
            kind: "task",
            actor: "FDI",
            title: `Task ${status.replace(/_/g, " ")}`,
            detail: null,
            state: status === "failed" ? "failed" : "done",
          });
        }
        break;
      }
      case "tool.started": {
        const key = `${e.run_id}:${str(p.agent)}:${str(p.step)}:${str(p.tool)}`;
        const item = push({
          key: e.id,
          kind: "tool",
          actor: specialistLabel(p.agent),
          title: toolLabel(p.tool),
          detail: null,
          state: "running",
        });
        openTools.set(key, item);
        break;
      }
      case "tool.completed": {
        const key = `${e.run_id}:${str(p.agent)}:${str(p.step)}:${str(p.tool)}`;
        const ok = p.ok !== false;
        const detail = [
          p.rejected ? "Rejected by you" : null,
          !ok && !p.rejected ? "Failed" : null,
          num(p.evidence) ? plural(num(p.evidence), "piece of Evidence", "pieces of Evidence") : null,
          p.duration_ms !== undefined ? `${(num(p.duration_ms) / 1000).toFixed(1)} s` : null,
        ].filter(Boolean).join(" · ") || null;
        const open = openTools.get(key);
        if (open) {
          open.state = ok ? "done" : "failed";
          open.detail = detail;
          openTools.delete(key);
        } else {
          push({
            key: e.id,
            kind: "tool",
            actor: specialistLabel(p.agent),
            title: toolLabel(p.tool),
            detail,
            state: ok ? "done" : "failed",
          });
        }
        break;
      }
      case "evidence.found":
        push({
          key: e.id,
          kind: "evidence",
          actor: "FDI",
          title: `Found ${plural(num(p.count), "piece of Evidence", "pieces of Evidence")}`,
          detail: toolLabel(p.tool),
          state: "done",
        });
        break;
      case "approval.requested": {
        const item = push({
          key: e.id,
          kind: "approval",
          actor: "FDI",
          title: "Waiting for your approval",
          detail: str(p.action).replace(/_/g, " ") || null,
          state: "waiting",
          approval_id: str(p.approval_id),
        });
        approvals.set(str(p.approval_id), item);
        break;
      }
      case "approval.decided": {
        const open = approvals.get(str(p.approval_id));
        const decision = str(p.decision) || str(p.status);
        const label = /^approve/.test(decision)
          ? "Approved"
          : /^reject/.test(decision)
            ? "Rejected"
            : decision === "withdrawn"
              ? "Withdrawn"
              : "Decided";
        if (open) {
          open.state = "done";
          open.title = `${label} by you`;
          delete open.approval_id;
        }
        break;
      }
      case "claims.verified":
        push({
          key: e.id,
          kind: "verification",
          actor: "Verification agent",
          title: `Verified ${plural(num(p.verified), "Claim")}`,
          detail: num(p.not_verified) ? `${num(p.not_verified)} not verified` : null,
          state: "done",
        });
        break;
      case "extraction.planned":
        push({
          key: e.id,
          kind: "saved",
          actor: "Extraction agent",
          title: `Extraction planned: ${plural(num(p.to_extract), "value")} to read`,
          detail:
            [
              num(p.reused) ? `${num(p.reused)} reused` : null,
              num(p.needs_review) ? `${num(p.needs_review)} need review` : null,
            ].filter(Boolean).join(" · ") || null,
          state: "done",
        });
        break;
      case "findings.saved":
        push({
          key: e.id,
          kind: "saved",
          actor: "FDI",
          title: `Saved ${plural(num(p.findings), "Finding")} to the Research session`,
          detail: num(p.snapshots) ? plural(num(p.snapshots), "Evidence snapshot") : null,
          state: "done",
        });
        break;
      case "report.saved":
        push({
          key: e.id,
          kind: "saved",
          actor: "Reporting agent",
          title: "Wrote the Research report",
          detail: p.fallback ? "FDI's own body (the model's draft cited unverified figures)" : null,
          state: "done",
        });
        break;
      case "run.cancel_requested":
        push({
          key: e.id,
          kind: "run",
          actor: "FDI",
          title: "Stopping at the next step",
          detail: null,
          state: "running",
        });
        break;
      case "run.completed": {
        const partial = str(p.status) === "completed_partial";
        push({
          key: e.id,
          kind: "end",
          actor: "FDI",
          title: partial ? "Stopped at its budget" : "Completed",
          detail: partial && p.stop_reason ? str(p.stop_reason).replace(/_/g, " ") : null,
          state: "done",
        });
        break;
      }
      case "run.failed":
        push({
          key: e.id,
          kind: "end",
          actor: "FDI",
          title: "Failed",
          detail: str(p.error) || null,
          state: "failed",
        });
        break;
      case "run.cancelled":
        push({ key: e.id, kind: "end", actor: "FDI", title: "Cancelled", detail: null, state: "done" });
        break;
      default:
        // agent.step / agent.started: counted, not drawn -- and any type a
        // newer backend adds is ignored rather than rendered raw.
        break;
    }
  }
  // A run that ended leaves nothing "running".
  const ended = new Set(items.filter((i) => i.kind === "end").map((i) => i.run_id));
  for (const item of items) {
    if (!ended.has(item.run_id)) continue;
    if (item.state === "running") item.state = "done";
    if (item.kind === "approval" && item.approval_id) {
      // A run that ended while waiting withdrew its Approvals.
      item.state = "done";
      item.title = "Approval withdrawn";
      delete item.approval_id;
    }
  }
  return items;
}

/** The Approvals still waiting for a decision, newest last. */
export const pendingApprovals = (items: readonly TimelineItem[]) =>
  items.filter((i) => i.kind === "approval" && i.approval_id);
