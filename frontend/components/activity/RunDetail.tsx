"use client";

/** One Agent run (S9, #38; drawer form since #89): the question, its
 *  specialists and their tasks, the live timeline of planning and tool
 *  calls, tokens, spend, duration and retry history, its Approvals, and its
 *  answer with citations -- with cancel and resume where they apply.
 *
 *  It lives in the Audit log's detail drawer, so it has no page chrome of
 *  its own. A run the viewer did not start (an admin reading someone else's
 *  Audit events) is not readable through `/agent-runs`, which stays
 *  owner-only; the drawer then shows the audit summary alone. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type ReactNode } from "react";

import { ApiError } from "@/lib/api";
import { resultParts } from "@/lib/api/schema";
import {
  cancelAgentRun,
  decideApproval,
  getAgentRun,
  getAgentTasks,
  resumeAgentRun,
} from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { duration } from "@/lib/format";
import { useSendOnce } from "@/lib/sendOnce";
import { specialistLabel } from "@/lib/timeline";
import { useRunEvents } from "@/lib/useEventFeed";
import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { AnswerView } from "@/components/research/AnswerView";
import { Timeline } from "@/components/research/Timeline";
import { Button, buttonClass } from "@/components/ui/Button";
import { SkeletonText } from "@/components/ui/Skeleton";

const ACTIVE = new Set(["queued", "running", "awaiting_approval"]);

export function RunDetail({
  runId,
  showQuestion = true,
  fallback,
}: {
  runId: string;
  showQuestion?: boolean;
  /** Shown beside the notice when the run cannot be read here. */
  fallback?: ReactNode;
}) {
  const queryClient = useQueryClient();
  const run = useQuery({
    queryKey: ["agent-run", runId],
    queryFn: () => getAgentRun(runId),
    refetchInterval: (q) => (q.state.data && ACTIVE.has(q.state.data.status) ? 3_000 : false),
  });
  // Follow the run only once it has answered: someone else's run answers
  // 404 on its tasks and events too.
  const readable = run.isSuccess;
  const feed = useRunEvents(readable ? runId : null, run.data?.dispatch_version ?? 1);
  const live = readable && feed.status !== "finished" && feed.status !== "error";
  const tasks = useQuery({
    queryKey: ["agent-tasks", runId],
    queryFn: () => getAgentTasks(runId),
    enabled: readable,
    refetchInterval: live ? 3_000 : false,
  });
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["agent-run", runId] });
    void queryClient.invalidateQueries({ queryKey: ["agent-tasks", runId] });
  };
  const cancel = useMutation({ mutationFn: () => cancelAgentRun(runId), onSuccess: refresh });
  const sendOnce = useSendOnce();
  const resume = useMutation({
    // A run that failed again is resumed again: another dispatch, another action.
    mutationFn: () => sendOnce([runId, run.data?.dispatch_version], (key) => resumeAgentRun(runId, key)),
    onSuccess: refresh,
  });
  const decide = useMutation({
    mutationFn: (v: { approvalId: string; decision: "approve" | "reject" }) => decideApproval(runId, v.approvalId, v.decision),
    onSuccess: refresh,
  });
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);

  if (run.isPending) {
    return (
      <div aria-busy="true" aria-label="Loading the Agent run">
        <SkeletonText lines={4} />
      </div>
    );
  }
  if (run.isError) {
    const missing = run.error instanceof ApiError && run.error.status === 404;
    return (
      <div style={{ display: "grid", gap: "var(--sp-3)" }}>
        {fallback}
        <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
          {missing
            ? "The run's own record (its plan, tool calls and answer) is visible only to the Invitee who started it, or it no longer exists."
            : (run.error as Error).message}
        </p>
      </div>
    );
  }

  const r = run.data;
  const running = (tasks.data?.tasks ?? []).filter((t) => t.status === "running");
  const answer = resultParts(r.result);
  const problem = (cancel.error ?? resume.error ?? decide.error) as Error | null;

  return (
    <div style={{ display: "grid", gap: "var(--sp-5)" }}>
      {showQuestion ? (
        <section aria-label="Question">
          <h3 className="eyebrow">Question</h3>
          <p style={{ marginTop: "var(--sp-1)", fontSize: "var(--text-sm)" }}>{r.request}</p>
        </section>
      ) : null}

      {r.conversation_id || ACTIVE.has(r.status) || r.status === "failed" ? (
        <div className="flex" style={{ gap: "var(--sp-2)", flexWrap: "wrap" }}>
          {r.conversation_id ? (
            <Link className={buttonClass("secondary", "sm")} href={`/research/${r.conversation_id}`}>
              Open the Conversation
            </Link>
          ) : null}
          {ACTIVE.has(r.status) ? (
            <Button size="sm" disabled={cancel.isPending || r.cancel_requested} onClick={() => cancel.mutate()}>
              {r.cancel_requested ? "Cancelling" : "Cancel"}
            </Button>
          ) : null}
          {r.status === "failed" ? (
            <Button size="sm" variant="primary" disabled={resume.isPending} onClick={() => resume.mutate()}>
              Resume from its checkpoint
            </Button>
          ) : null}
        </div>
      ) : null}
      {problem ? <p role="alert">{problem.message}</p> : null}

      <dl style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(8rem, 1fr))", gap: "var(--sp-3)" }}>
        {[
          ["Status", `${r.status.replace(/_/g, " ")}${r.stop_reason ? ` (${r.stop_reason.replace(/_/g, " ")})` : ""}`],
          ["Now", running.length ? running.map((t) => specialistLabel(t.specialist)).join(", ") : ACTIVE.has(r.status) ? "Waiting" : "—"],
          ["Duration", r.usage.duration_s !== null && r.usage.duration_s !== undefined ? `${Math.round(r.usage.duration_s)} s` : duration(r.started_at, r.finished_at)],
          ["Tokens", `${(r.usage.input_tokens + r.usage.output_tokens).toLocaleString("en-IN")} (${r.usage.input_tokens.toLocaleString("en-IN")} in)`],
          ["Model calls", String(r.usage.llm_calls)],
          ["Tool calls", String(r.usage.tool_calls)],
          ["Spend", `₹${r.usage.cost_inr.toFixed(2)}`],
          ["Retries", r.dispatch_version > 1 ? `Resumed ${r.dispatch_version - 1}×` : "None"],
        ].map(([k, v]) => (
          <div key={k}>
            <dt className="eyebrow">{k}</dt>
            <dd className="data" style={{ fontSize: "var(--text-sm)", marginTop: 2 }}>{v}</dd>
          </div>
        ))}
      </dl>
      {r.error ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{r.error}</p> : null}

      <section aria-label="Tasks">
        <h3 className="eyebrow">Tasks</h3>
        <div className="table-scroll" style={{ marginTop: "var(--sp-2)" }}>
          <table className="ledger-table">
            <thead><tr><th scope="col">Specialist</th><th scope="col">Task</th><th scope="col">Status</th><th scope="col" className="num">Tool calls</th><th scope="col" className="num">Attempts</th><th scope="col" className="num">Duration</th></tr></thead>
            <tbody>
              {(tasks.data?.tasks ?? []).map((t) => (
                <tr key={t.task_id}>
                  <td style={{ whiteSpace: "nowrap" }}>{specialistLabel(t.specialist)}</td>
                  <td style={{ fontSize: "var(--text-xs)" }}>{t.description}{t.error ? <span style={{ display: "block" }}>{t.error}</span> : null}</td>
                  <td style={{ textDecoration: t.status === "failed" ? "line-through" : undefined }}>{t.status.replace(/_/g, " ")}</td>
                  <td className="num data">{t.tool_calls}</td>
                  <td className="num data">{t.attempts}{t.attempts > 1 ? " ↻" : ""}</td>
                  <td className="num data">{duration(t.started_at, t.finished_at)}</td>
                </tr>
              ))}
              {tasks.isSuccess && tasks.data.tasks.length === 0 ? (
                <tr><td colSpan={6} style={{ color: "var(--ink-soft)" }}>No tasks were dispatched.</td></tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </section>

      {answer.answer || answer.claims.length ? (
        <section aria-label="Answer">
          <h3 className="eyebrow">Answer</h3>
          <div className="sheet-flat" style={{ padding: "var(--sp-4)", marginTop: "var(--sp-2)" }}>
            <AnswerView text={answer.answer ?? ""} claims={answer.claims} citations={answer.citations}
              notVerified={answer.notVerified} activeEvidence={evidence?.evidence_id ?? null}
              onOpenEvidence={setEvidence} />
          </div>
          {evidence ? (
            <div style={{ marginTop: "var(--sp-3)", height: "28rem" }}>
              <EvidencePanel target={evidence} companyId={r.company_id ?? null} onClose={() => setEvidence(null)} />
            </div>
          ) : null}
        </section>
      ) : null}

      <div className="sheet-flat" style={{ minHeight: 0 }}>
        <Timeline events={feed.events} status={feed.status} approvals={r.approvals}
          label="Plan, tasks and tool calls"
          deciding={decide.isPending ? (decide.variables?.approvalId ?? null) : null}
          onDecide={(_run, approvalId, decision) => decide.mutate({ approvalId, decision })} />
      </div>
    </div>
  );
}
