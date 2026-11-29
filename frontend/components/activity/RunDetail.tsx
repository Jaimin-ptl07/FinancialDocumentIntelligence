"use client";

/** One Agent run (S9, #38): its specialists and their tasks, the live
 *  timeline of tool events, tokens, cost, duration and retry history, its
 *  Approvals, and its answer -- with cancel and resume where they apply. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { resultParts } from "@/lib/api/schema";
import {
  cancelAgentRun,
  decideApproval,
  getAgentRun,
  getAgentTasks,
  resumeAgentRun,
} from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { specialistLabel } from "@/lib/timeline";
import { useRunEvents } from "@/lib/useEventFeed";
import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { AnswerView } from "@/components/research/AnswerView";
import { Timeline } from "@/components/research/Timeline";
import { PageHeader } from "@/components/shell/PageHeader";
import { Panels } from "@/components/shell/Panels";
import { duration } from "./AgentActivity";

const ACTIVE = new Set(["queued", "running", "awaiting_approval"]);

export function RunDetail({ runId }: { runId: string }) {
  const queryClient = useQueryClient();
  const run = useQuery({
    queryKey: ["agent-run", runId],
    queryFn: () => getAgentRun(runId),
    refetchInterval: (q) => (q.state.data && ACTIVE.has(q.state.data.status) ? 3_000 : false),
  });
  const feed = useRunEvents(runId, run.data?.dispatch_version ?? 1);
  const live = feed.status !== "finished" && feed.status !== "error";
  const tasks = useQuery({
    queryKey: ["agent-tasks", runId],
    queryFn: () => getAgentTasks(runId),
    refetchInterval: live ? 3_000 : false,
  });
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["agent-run", runId] });
    void queryClient.invalidateQueries({ queryKey: ["agent-tasks", runId] });
  };
  const cancel = useMutation({ mutationFn: () => cancelAgentRun(runId), onSuccess: refresh });
  const resume = useMutation({ mutationFn: () => resumeAgentRun(runId), onSuccess: refresh });
  const decide = useMutation({
    mutationFn: (v: { approvalId: string; decision: "approve" | "reject" }) => decideApproval(runId, v.approvalId, v.decision),
    onSuccess: refresh,
  });
  const [panel, setPanel] = useState("run");
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);

  const r = run.data;
  const running = (tasks.data?.tasks ?? []).filter((t) => t.status === "running");
  const answer = r ? resultParts(r.result) : null;
  const problem = (cancel.error ?? resume.error ?? decide.error) as Error | null;

  return (
    <>
      <PageHeader eyebrow="Agent run" title={r ? (r.request.length > 90 ? `${r.request.slice(0, 90)}…` : r.request) : "…"}>
        {r?.conversation_id ? <Link className="btn" href={`/research/${r.conversation_id}`}>Open the Conversation</Link> : null}
        {r && ACTIVE.has(r.status) ? (
          <button type="button" className="btn" disabled={cancel.isPending || r.cancel_requested} onClick={() => cancel.mutate()}>
            {r.cancel_requested ? "Cancelling" : "Cancel"}
          </button>
        ) : null}
        {r?.status === "failed" ? (
          <button type="button" className="btn btn-primary" disabled={resume.isPending} onClick={() => resume.mutate()}>
            Resume from its checkpoint
          </button>
        ) : null}
      </PageHeader>
      {run.isError ? <p role="alert" style={{ padding: "var(--sp-6)" }}>{(run.error as Error).message}</p> : null}
      {problem ? <p role="alert" style={{ padding: "var(--sp-3) var(--sp-8)" }}>{problem.message}</p> : null}
      <Panels
        label="Agent run"
        active={panel}
        onActivate={setPanel}
        panels={[
          {
            id: "run",
            label: "Run",
            content: (
              <div style={{ overflowY: "auto", padding: "var(--sp-5) var(--sp-6)", minHeight: 0 }}>
                {r ? (
                  <dl style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(9rem, 1fr))", gap: "var(--sp-3)" }}>
                    {[
                      ["Status", `${r.status.replace(/_/g, " ")}${r.stop_reason ? ` (${r.stop_reason.replace(/_/g, " ")})` : ""}`],
                      ["Now", running.length ? running.map((t) => specialistLabel(t.specialist)).join(", ") : ACTIVE.has(r.status) ? "Waiting" : "—"],
                      ["Duration", r.usage.duration_s !== null && r.usage.duration_s !== undefined ? `${Math.round(r.usage.duration_s)} s` : duration(r.started_at, r.finished_at)],
                      ["Tokens", `${(r.usage.input_tokens + r.usage.output_tokens).toLocaleString("en-IN")} (${r.usage.input_tokens.toLocaleString("en-IN")} in)`],
                      ["Model calls", String(r.usage.llm_calls)],
                      ["Tool calls", String(r.usage.tool_calls)],
                      ["Cost", `₹${r.usage.cost_inr.toFixed(2)}`],
                      ["Retries", r.dispatch_version > 1 ? `Resumed ${r.dispatch_version - 1}×` : "None"],
                    ].map(([k, v]) => (
                      <div key={k}>
                        <dt className="eyebrow">{k}</dt>
                        <dd className="data" style={{ fontSize: "var(--text-sm)", marginTop: 2 }}>{v}</dd>
                      </div>
                    ))}
                  </dl>
                ) : null}
                {r?.error ? <p role="alert" style={{ marginTop: "var(--sp-3)", fontSize: "var(--text-sm)" }}>{r.error}</p> : null}

                <h2 className="eyebrow" style={{ marginTop: "var(--sp-6)" }}>Specialists</h2>
                <table className="ledger-table" style={{ marginTop: "var(--sp-2)" }}>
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
                  </tbody>
                </table>

                {answer && (answer.answer || answer.claims.length) ? (
                  <section aria-label="Result" style={{ marginTop: "var(--sp-6)" }}>
                    <h2 className="eyebrow">Result</h2>
                    <div className="sheet-flat" style={{ padding: "var(--sp-4)", marginTop: "var(--sp-2)" }}>
                      <AnswerView text={answer.answer ?? ""} claims={answer.claims} citations={answer.citations}
                        notVerified={answer.notVerified} activeEvidence={evidence?.evidence_id ?? null}
                        onOpenEvidence={(t) => { setEvidence(t); setPanel("sources"); }} />
                    </div>
                  </section>
                ) : null}
              </div>
            ),
          },
          {
            id: "sources",
            label: "Timeline & Evidence",
            width: "wide",
            content: (
              <div className="flex flex-col" style={{ minHeight: 0, height: "100%" }}>
                <div style={{ flex: evidence ? "0 0 40%" : 1, minHeight: 0, display: "flex", flexDirection: "column", borderBottom: evidence ? "var(--hairline)" : undefined }}>
                  <Timeline events={feed.events} status={feed.status} approvals={r?.approvals ?? []}
                    deciding={decide.isPending ? (decide.variables?.approvalId ?? null) : null}
                    onDecide={(_run, approvalId, decision) => decide.mutate({ approvalId, decision })} />
                </div>
                {evidence ? (
                  <div style={{ flex: 1, minHeight: 0 }}>
                    <EvidencePanel target={evidence} companyId={r?.company_id ?? null} onClose={() => setEvidence(null)} />
                  </div>
                ) : null}
              </div>
            ),
          },
        ]}
      />
    </>
  );
}
