"use client";

/** Research reports (S9, #38): generate one from a Research session,
 *  preview it with its citations -- every figure a reference mark that opens
 *  its Evidence -- and download it as Markdown or HTML through the existing
 *  presigned-URL path. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { reportBody, type ResearchReport } from "@/lib/api/schema";
import {
  exportResearchReport,
  generateResearchReport,
  getResearchReport,
  listResearchReports,
  listResearchSessions,
} from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { useSendOnce } from "@/lib/sendOnce";
import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { CitationMark } from "@/components/research/CitationMark";
import { NotVerifiedBlock } from "@/components/research/AnswerView";
import { Panels } from "@/components/shell/Panels";
import { Button } from "@/components/ui/Button";

const KINDS = [
  { value: "financial_analysis", label: "Financial analysis" },
  { value: "multi_year_comparison", label: "Multi-year comparison" },
  { value: "management_discussion_summary", label: "Management discussion summary" },
  { value: "risk_summary", label: "Risk summary" },
  { value: "custom", label: "Custom" },
] as const;

type Kind = (typeof KINDS)[number]["value"];

/** Research reports of one Company's sessions, or -- with `sessionId` --
 *  of one session. Given `onOpenEvidence`, it renders inline and the caller
 *  owns the Evidence panel (a Research session's page already has one). */
export function ResearchReports({
  companyId,
  sessionId,
  onOpenEvidence,
  activeEvidence,
}: {
  companyId?: string;
  sessionId?: string;
  onOpenEvidence?: (t: EvidenceTarget) => void;
  activeEvidence?: string | null;
}) {
  const sessions = useQuery({
    queryKey: ["research-sessions", companyId ?? null],
    queryFn: () => listResearchSessions(companyId),
  });
  const reports = useQuery({
    queryKey: ["research-reports", sessionId ?? null],
    queryFn: () => listResearchReports(sessionId),
    refetchInterval: (q) => ((q.state.data?.reports ?? []).some((r) => r.status === "generating") ? 3_000 : false),
  });
  const mine = new Set((sessions.data?.sessions ?? []).map((s) => s.research_session_id));
  const list = (reports.data?.reports ?? []).filter((r) => sessionId || mine.has(r.research_session_id));
  const [selected, setSelected] = useState<string | null>(null);
  const [panel, setPanel] = useState("reports");
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);
  const current = list.find((r) => r.research_report_id === selected) ?? list[0] ?? null;

  if (onOpenEvidence) {
    return (
      <div>
        <GenerateForm sessions={(sessions.data?.sessions ?? []).filter((s) => !sessionId || s.research_session_id === sessionId)}
          onStarted={(id) => setSelected(id)} />
        <ul className="flex" style={{ gap: "var(--sp-2)", flexWrap: "wrap", marginTop: "var(--sp-4)" }}>
          {list.map((r) => (
            <li key={r.research_report_id}>
              <button type="button" aria-pressed={current?.research_report_id === r.research_report_id}
                className={current?.research_report_id === r.research_report_id ? "btn btn-primary" : "btn"}
                onClick={() => setSelected(r.research_report_id)}>
                {r.title || "Untitled report"} · {r.status}
              </button>
            </li>
          ))}
        </ul>
        {current ? (
          <ReportPreview key={current.research_report_id} reportId={current.research_report_id}
            activeEvidence={activeEvidence ?? null} onOpenEvidence={onOpenEvidence} />
        ) : null}
      </div>
    );
  }

  return (
    <Panels
      label="Research reports"
      active={panel}
      onActivate={setPanel}
      panels={[
        {
          id: "reports",
          label: "Reports",
          width: "narrow",
          content: (
            <div style={{ overflowY: "auto", padding: "var(--sp-4)" }}>
              <GenerateForm sessions={(sessions.data?.sessions ?? []).filter((s) => !sessionId || s.research_session_id === sessionId)}
                onStarted={(id) => setSelected(id)} />
              <h2 className="eyebrow" style={{ marginTop: "var(--sp-5)" }}>Reports</h2>
              <ul style={{ marginTop: "var(--sp-1)" }}>
                {list.map((r) => (
                  <li key={r.research_report_id}>
                    <button type="button" onClick={() => { setSelected(r.research_report_id); setPanel("preview"); }}
                      aria-current={current?.research_report_id === r.research_report_id ? "true" : undefined}
                      style={{ display: "block", width: "100%", textAlign: "left", padding: "var(--sp-2) 0", borderBottom: "1px solid var(--rule-soft)", background: "transparent", cursor: "pointer",
                        fontWeight: current?.research_report_id === r.research_report_id ? 600 : 400 }}>
                      <span style={{ fontSize: "var(--text-sm)" }}>{r.title || "Untitled report"}</span>
                      <span className="data" style={{ display: "block", fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>
                        {r.status} · {new Date(r.created_at).toLocaleDateString()}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
              {reports.isSuccess && list.length === 0 ? (
                <p style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>No Research reports yet.</p>
              ) : null}
            </div>
          ),
        },
        {
          id: "preview",
          label: "Preview",
          content: current ? (
            <ReportPreview key={current.research_report_id} reportId={current.research_report_id}
              activeEvidence={evidence?.evidence_id ?? null}
              onOpenEvidence={(t) => { setEvidence(t); setPanel("evidence"); }} />
          ) : (
            <p style={{ padding: "var(--sp-6)", color: "var(--ink-soft)", fontSize: "var(--text-sm)" }}>
              Generate a Research report from a Research session to preview it here.
            </p>
          ),
        },
        {
          id: "evidence",
          label: "Evidence",
          width: "wide",
          content: <EvidencePanel target={evidence} companyId={companyId ?? null} onClose={evidence ? () => setEvidence(null) : undefined} />,
        },
      ]}
    />
  );
}

function GenerateForm({ sessions, onStarted }: {
  sessions: { research_session_id: string; title: string }[];
  onStarted: (reportId: string) => void;
}) {
  const queryClient = useQueryClient();
  const [sessionId, setSessionId] = useState("");
  const [kind, setKind] = useState<Kind>("financial_analysis");
  const [title, setTitle] = useState("");
  const [instructions, setInstructions] = useState("");
  const chosen = sessionId || sessions[0]?.research_session_id || "";
  const sendOnce = useSendOnce();
  const generate = useMutation({
    mutationFn: () => {
      const body = { research_session_id: chosen, kind, title: title || null, instructions };
      return sendOnce(body, (key) => generateResearchReport(body, key));
    },
    onSuccess: (accepted) => {
      void queryClient.invalidateQueries({ queryKey: ["research-reports"] });
      onStarted(accepted.research_report_id);
    },
  });
  if (sessions.length === 0) {
    return (
      <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
        Save a Conversation as a Research session first; a report is written from its verified Findings.
      </p>
    );
  }
  return (
    <form aria-label="Generate a Research report" onSubmit={(e) => { e.preventDefault(); generate.mutate(); }}>
      <h2 className="eyebrow">Generate a report</h2>
      <label style={{ display: "block", fontSize: "var(--text-xs)", marginTop: "var(--sp-2)" }}>
        Research session
        <select className="input" value={chosen} onChange={(e) => setSessionId(e.target.value)} style={{ marginTop: 2 }}>
          {sessions.map((s) => <option key={s.research_session_id} value={s.research_session_id}>{s.title}</option>)}
        </select>
      </label>
      <label style={{ display: "block", fontSize: "var(--text-xs)", marginTop: "var(--sp-2)" }}>
        Kind
        <select className="input" value={kind} onChange={(e) => setKind(e.target.value as Kind)} style={{ marginTop: 2 }}>
          {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
        </select>
      </label>
      <label style={{ display: "block", fontSize: "var(--text-xs)", marginTop: "var(--sp-2)" }}>
        Title (optional)
        <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} style={{ marginTop: 2 }} />
      </label>
      <label style={{ display: "block", fontSize: "var(--text-xs)", marginTop: "var(--sp-2)" }}>
        Instructions (optional)
        <textarea className="input" rows={2} value={instructions} onChange={(e) => setInstructions(e.target.value)} style={{ marginTop: 2 }} />
      </label>
      <Button variant="primary" type="submit" disabled={!chosen || generate.isPending} style={{ marginTop: "var(--sp-2)" }}>
        {generate.isPending ? "Starting" : "Generate"}
      </Button>
      {generate.isError ? <p role="alert" style={{ fontSize: "var(--text-xs)" }}>{(generate.error as Error).message}</p> : null}
    </form>
  );
}

export function ReportPreview({ reportId, activeEvidence, onOpenEvidence }: {
  reportId: string; activeEvidence: string | null; onOpenEvidence: (t: EvidenceTarget) => void;
}) {
  const report = useQuery({
    queryKey: ["research-report", reportId],
    queryFn: () => getResearchReport(reportId),
    refetchInterval: (q) => (q.state.data?.status === "generating" ? 3_000 : false),
  });
  if (report.isError) return <p role="alert" style={{ padding: "var(--sp-6)" }}>{(report.error as Error).message}</p>;
  if (!report.data) return <p style={{ padding: "var(--sp-6)", color: "var(--ink-soft)" }}>Loading…</p>;
  return <ReportBodyView report={report.data} activeEvidence={activeEvidence} onOpenEvidence={onOpenEvidence} />;
}

export function ReportBodyView({ report, activeEvidence, onOpenEvidence }: {
  report: ResearchReport; activeEvidence: string | null; onOpenEvidence: (t: EvidenceTarget) => void;
}) {
  const body = reportBody(report);
  const [problem, setProblem] = useState<string | null>(null);
  const download = async (format: "markdown" | "html") => {
    setProblem(null);
    try {
      const out = await exportResearchReport(report.research_report_id, format);
      window.location.assign(out.url);
    } catch (e) {
      setProblem((e as Error).message);
    }
  };
  const claimByN = new Map((body?.claims ?? []).map((c) => [c.n, c]));
  const openClaim = (n: number) => {
    const c = claimByN.get(n);
    const cite = c?.citations[0];
    if (cite) {
      onOpenEvidence({ evidence_id: cite.evidence_id, doc_id: cite.doc_id, page: cite.page, label: c?.claim.text ?? null });
    }
  };
  const marks = (ns: number[]) =>
    ns.map((n) => (
      <CitationMark key={n} n={n} label={`Show the Evidence for claim ${n}`}
        active={Boolean(activeEvidence && claimByN.get(n)?.citations.some((x) => x.evidence_id === activeEvidence))}
        disabled={!claimByN.get(n)?.citations.length} onOpen={() => openClaim(n)} />
    ));

  return (
    <article style={{ overflowY: "auto", padding: "var(--sp-6) var(--sp-8)", maxWidth: "80ch" }}>
      <div className="flex items-center justify-between" style={{ gap: "var(--sp-3)" }}>
        <span className="eyebrow">{report.kind.replace(/_/g, " ")} · {report.status}</span>
        <span className="flex" style={{ gap: "var(--sp-2)" }}>
          {(report.formats ?? []).includes("markdown") ? (
            <Button onClick={() => void download("markdown")}>Download Markdown</Button>
          ) : null}
          {(report.formats ?? []).includes("html") ? (
            <Button onClick={() => void download("html")}>Download HTML</Button>
          ) : null}
        </span>
      </div>
      {problem ? <p role="alert" style={{ fontSize: "var(--text-xs)" }}>{problem}</p> : null}
      <h1 className="display" style={{ fontSize: "var(--text-lg)", marginTop: "var(--sp-3)" }}>{body?.title || report.title}</h1>
      {report.status === "generating" ? (
        <p role="status" style={{ color: "var(--ink-soft)", marginTop: "var(--sp-3)" }}>Writing the report… it appears here when it is ready.</p>
      ) : null}
      {report.status === "failed" ? <p role="alert" style={{ marginTop: "var(--sp-3)" }}>{report.error ?? "The report could not be written."}</p> : null}
      {body?.sections.map((s, i) => (
        <section key={i} style={{ marginTop: "var(--sp-5)" }}>
          <h2 style={{ fontSize: "var(--text-md)", fontWeight: 600 }}>{s.heading}</h2>
          {s.paragraphs.map((p, j) => (
            <p key={j} style={{ marginTop: "var(--sp-2)", lineHeight: 1.65 }}>
              {p.text} {marks(p.claims)}
            </p>
          ))}
          {s.tables.map((t, j) => (
            <table key={j} className="ledger-table" style={{ marginTop: "var(--sp-3)" }}>
              <caption style={{ textAlign: "left", fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>{t.title} {marks(t.claims)}</caption>
              <thead><tr>{t.columns.map((c, k) => <th key={k} scope="col">{c}</th>)}</tr></thead>
              <tbody>{t.rows.map((r, k) => <tr key={k}>{r.map((c, m) => <td key={m} className={m ? "num data" : undefined}>{c}</td>)}</tr>)}</tbody>
            </table>
          ))}
        </section>
      ))}
      {body && body.claims.length > 0 ? (
        <section aria-label="References" style={{ marginTop: "var(--sp-6)" }}>
          <h2 className="eyebrow">References</h2>
          <ol style={{ marginTop: "var(--sp-2)" }}>
            {body.claims.map((c) => (
              <li key={c.n} className="flex items-baseline" style={{ gap: "var(--sp-2)", fontSize: "var(--text-xs)", padding: "var(--sp-1) 0" }}>
                <span className="data">[{c.n}]</span>
                <span style={{ flex: 1 }}>{c.claim.text}
                  <span style={{ color: "var(--ink-soft)" }}>
                    {" — "}{c.citations.map((x) => [x.doc_key ?? x.doc_id, x.fiscal_year, x.page ? `p${x.page}` : null].filter(Boolean).join(" ")).join("; ")}
                  </span>
                </span>
                {marks([c.n])}
              </li>
            ))}
          </ol>
        </section>
      ) : null}
      {body && body.not_verified.length > 0 ? <NotVerifiedBlock notVerified={body.not_verified} claims={[]} /> : null}
    </article>
  );
}
