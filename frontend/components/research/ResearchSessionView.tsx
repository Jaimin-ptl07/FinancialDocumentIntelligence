"use client";

/** A saved Research session (S9, #38): its Findings and the Claims they
 *  rest on, the Evidence snapshots it keeps, the Metric and comparison
 *  results it saved, and its Research reports -- reopened later and
 *  continued, the same way a Conversation's memory carries forward. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import type { Claim } from "@/lib/api/schema";
import {
  getResearchSession,
  getSessionResults,
  listFindings,
  listSessionEvidence,
  postSessionMessage,
  updateResearchSession,
} from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { RefMark } from "@/components/data/RefMark";
import { PageHeader } from "@/components/shell/PageHeader";
import { Panels } from "@/components/shell/Panels";
import { ResearchReports } from "@/components/reports/ResearchReports";
import { StatusMark } from "./StatusMark";

export function ResearchSessionView({ sessionId }: { sessionId: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const session = useQuery({ queryKey: ["research-session", sessionId], queryFn: () => getResearchSession(sessionId) });
  const findings = useQuery({ queryKey: ["findings", sessionId], queryFn: () => listFindings(sessionId) });
  const evidence = useQuery({ queryKey: ["session-evidence", sessionId], queryFn: () => listSessionEvidence(sessionId) });
  const results = useQuery({ queryKey: ["session-results", sessionId], queryFn: () => getSessionResults(sessionId) });
  const [panel, setPanel] = useState("findings");
  const [view, setView] = useState<"findings" | "reports">("findings");
  const [target, setTarget] = useState<EvidenceTarget | null>(null);
  const [question, setQuestion] = useState("");
  const open = (t: EvidenceTarget) => {
    setTarget(t);
    setPanel("evidence");
  };
  const snapshots = new Map((evidence.data?.evidence ?? []).map((e) => [e.evidence_id, e]));
  const targetFor = (id: string, label: string): EvidenceTarget => {
    const s = snapshots.get(id);
    return { evidence_id: id, doc_id: s?.doc_id ?? null, page: s?.page ?? null, label };
  };

  const proceed = useMutation({
    mutationFn: () => postSessionMessage(sessionId, { message: question.trim() }),
    onSuccess: (posted) => router.push(`/research/${posted.conversation_id}`),
  });
  const archive = useMutation({
    mutationFn: (status: "active" | "archived") => updateResearchSession(sessionId, { status }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["research-session", sessionId] }),
  });

  const s = session.data;
  return (
    <>
      <PageHeader eyebrow="Research session" title={s?.title ?? "…"} lede={s?.description || undefined}>
        {s?.conversation_id ? <Link className="btn" href={`/research/${s.conversation_id}`}>Open its Conversation</Link> : null}
        {s?.company_id ? <Link className="btn" href={`/companies/${s.company_id}`}>Company</Link> : null}
        {s ? (
          <button type="button" className="btn" disabled={archive.isPending}
            onClick={() => archive.mutate(s.status === "archived" ? "active" : "archived")}>
            {s.status === "archived" ? "Reopen" : "Archive"}
          </button>
        ) : null}
      </PageHeader>
      {session.isError ? <p role="alert" style={{ padding: "var(--sp-6)" }}>{(session.error as Error).message}</p> : null}
      <Panels
        label="Research session"
        active={panel}
        onActivate={setPanel}
        panels={[
          {
            id: "findings",
            label: "Findings & reports",
            content: (
              <div style={{ overflowY: "auto", padding: "var(--sp-5) var(--sp-6)", minHeight: 0 }}>
                <form aria-label="Continue the research" onSubmit={(e) => { e.preventDefault(); if (question.trim()) proceed.mutate(); }}
                  className="flex" style={{ gap: "var(--sp-2)" }}>
                  <label className="sr-only" htmlFor="continue">Continue the research</label>
                  <input id="continue" className="input" value={question} onChange={(e) => setQuestion(e.target.value)}
                    placeholder="Continue: ask a follow-up that builds on these Findings" />
                  <button type="submit" className="btn btn-primary" disabled={!question.trim() || proceed.isPending}>Continue</button>
                </form>
                {proceed.isError ? <p role="alert" style={{ fontSize: "var(--text-xs)" }}>{(proceed.error as Error).message}</p> : null}

                <div role="group" aria-label="Show" className="flex" style={{ gap: "var(--sp-1)", marginTop: "var(--sp-4)" }}>
                  <button type="button" aria-pressed={view === "findings"} className={view === "findings" ? "btn btn-primary" : "btn"} onClick={() => setView("findings")}>Findings</button>
                  <button type="button" aria-pressed={view === "reports"} className={view === "reports" ? "btn btn-primary" : "btn"} onClick={() => setView("reports")}>Research reports</button>
                </div>

                {view === "findings" ? (
                  <>
                    <ul style={{ marginTop: "var(--sp-4)" }}>
                      {(findings.data?.findings ?? []).map((f) => (
                        <li key={f.finding_id} className="sheet-flat" style={{ padding: "var(--sp-3) var(--sp-4)", marginBottom: "var(--sp-3)" }}>
                          <div className="flex items-baseline justify-between" style={{ gap: "var(--sp-2)" }}>
                            <h3 style={{ fontSize: "var(--text-base)", fontWeight: 600 }}>{f.title}</h3>
                            <StatusMark status={f.status} />
                          </div>
                          {f.description ? <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)", marginTop: "var(--sp-1)" }}>{f.description}</p> : null}
                          <ul style={{ marginTop: "var(--sp-2)" }}>
                            {(f.claims as unknown as Claim[]).map((c) => (
                              <li key={c.claim_id} className="flex items-baseline" style={{ gap: "var(--sp-2)", fontSize: "var(--text-sm)", padding: "2px 0" }}>
                                <span style={{ flex: 1 }}>{c.text}</span>
                                <StatusMark status={c.status} />
                                {c.evidence_ids?.slice(0, 3).map((id) => (
                                  <RefMark key={id} page={snapshots.get(id)?.page ?? null} label={`Show the Evidence for “${c.text}”`}
                                    active={target?.evidence_id === id} onClick={() => open(targetFor(id, c.text))} />
                                ))}
                              </li>
                            ))}
                          </ul>
                        </li>
                      ))}
                    </ul>
                    {findings.isSuccess && (findings.data?.findings ?? []).length === 0 ? (
                      <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)", marginTop: "var(--sp-3)" }}>No Findings saved yet.</p>
                    ) : null}
                    <SavedResults results={results.data} />
                  </>
                ) : (
                  <div style={{ marginTop: "var(--sp-4)" }}>
                    <ResearchReports sessionId={sessionId} companyId={s?.company_id ?? undefined}
                      onOpenEvidence={open} activeEvidence={target?.evidence_id ?? null} />
                  </div>
                )}
              </div>
            ),
          },
          {
            id: "evidence",
            label: "Evidence",
            width: "wide",
            content: <EvidencePanel target={target} companyId={s?.company_id ?? null} onClose={target ? () => setTarget(null) : undefined} />,
          },
        ]}
      />
    </>
  );
}

function SavedResults({ results }: { results: Awaited<ReturnType<typeof getSessionResults>> | undefined }) {
  if (!results || (results.analytics.length === 0 && results.comparisons.length === 0)) return null;
  return (
    <section aria-label="Saved results" style={{ marginTop: "var(--sp-6)" }}>
      <h2 className="eyebrow">Saved calculations</h2>
      <table className="ledger-table" style={{ marginTop: "var(--sp-2)" }}>
        <thead><tr><th scope="col">Metric</th><th scope="col">Fiscal year</th><th scope="col" className="num">Value</th><th scope="col">Formula</th><th scope="col">Notes</th></tr></thead>
        <tbody>
          {results.analytics.map((a) => (
            <tr key={a.analytics_result_id}>
              <td>{a.metric.replace(/_/g, " ")}</td>
              <td className="data">{a.fiscal_year} · {a.basis}</td>
              <td className="num data">{a.value ?? "—"}</td>
              <td className="data" style={{ fontSize: "var(--text-2xs)" }}>{a.formula}</td>
              <td style={{ fontSize: "var(--text-xs)" }}>{[...a.reasons, ...a.warnings].join("; ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {results.comparisons.map((c) => (
        <div key={c.comparison_result_id} style={{ marginTop: "var(--sp-3)", fontSize: "var(--text-sm)" }}>
          <strong>{c.measure.replace(/_/g, " ")}</strong> across {c.mode === "companies" ? "Companies" : "Fiscal years"}:{" "}
          {c.comparable ? "comparable" : <span style={{ textDecoration: "underline dotted" }}>not comparable — {c.reasons.join("; ")}</span>}
        </div>
      ))}
    </section>
  );
}

