"use client";

/** A Company at a glance (S9, #38; design §12 Company overview): identity,
 *  Reports by Fiscal year and the years covered, the latest key figures,
 *  how complete its extraction is, its recent Research sessions and its
 *  recent agent activity. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { factFigure, KEY_CONCEPTS } from "@/lib/concepts";
import { completeness } from "@/lib/extraction";
import {
  getFinancialHistory,
  getReportValues,
  listAgentRuns,
  listCompanyReports,
  listIdentifiers,
  listResearchSessions,
  listSchemas,
} from "@/lib/api/v1client";
import { defaultSchema } from "./CompanyReports";

function Card({ title, children, action }: { title: string; children: React.ReactNode; action?: React.ReactNode }) {
  return (
    <section aria-label={title} className="sheet" style={{ padding: "var(--sp-4) var(--sp-5)" }}>
      <div className="flex items-baseline justify-between" style={{ marginBottom: "var(--sp-3)" }}>
        <h2 className="eyebrow">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

const muted = { color: "var(--ink-soft)", fontSize: "var(--text-sm)" } as const;

export function CompanyOverview({ companyId }: { companyId: string }) {
  const base = `/companies/${companyId}`;
  const identifiers = useQuery({ queryKey: ["identifiers", companyId], queryFn: () => listIdentifiers(companyId) });
  const reports = useQuery({ queryKey: ["company-reports", companyId], queryFn: () => listCompanyReports(companyId) });
  const history = useQuery({
    queryKey: ["history", companyId, "key", "consolidated"],
    queryFn: () => getFinancialHistory(companyId, KEY_CONCEPTS.map((c) => c.tag), "consolidated"),
  });
  const sessions = useQuery({
    queryKey: ["research-sessions", companyId],
    queryFn: () => listResearchSessions(companyId),
  });
  const runs = useQuery({
    queryKey: ["agent-runs", { companyId }],
    queryFn: () => listAgentRuns({ companyId, limit: 5 }),
  });
  const schemas = useQuery({ queryKey: ["extraction-schemas"], queryFn: listSchemas });
  const schema = defaultSchema(schemas.data?.schemas ?? []);
  const list = reports.data?.reports ?? [];
  const latestReady = list.find((r) => r.processing_status === "ready") ?? null;
  const values = useQuery({
    queryKey: ["report-values", latestReady?.doc_id, schema?.id],
    queryFn: () => getReportValues(latestReady!.doc_id, schema!.id),
    enabled: Boolean(latestReady && schema),
  });

  const years = [...new Set(list.map((r) => r.fiscal_year).filter(Boolean))] as string[];
  const latestYear = history.data?.fiscal_years.at(-1) ?? null;
  const done = values.data ? completeness(values.data) : null;

  return (
    <div
      style={{
        padding: "var(--sp-6) var(--sp-8)",
        display: "grid",
        gap: "var(--sp-5)",
        gridTemplateColumns: "repeat(auto-fit, minmax(20rem, 1fr))",
        alignItems: "start",
      }}
    >
      <Card title="Identity">
        <dl style={{ fontSize: "var(--text-sm)", display: "grid", gridTemplateColumns: "auto 1fr", gap: "var(--sp-1) var(--sp-4)" }}>
          {(identifiers.data?.identifiers ?? []).map((i) => (
            <div key={i.id} style={{ display: "contents" }}>
              <dt style={{ color: "var(--ink-soft)" }}>{i.type.replace(/_/g, " ").toUpperCase()}</dt>
              <dd className="data">{i.value}</dd>
            </div>
          ))}
        </dl>
        {identifiers.isSuccess && (identifiers.data?.identifiers ?? []).length === 0 ? (
          <p style={muted}>No aliases or exchange codes recorded.</p>
        ) : null}
        <p style={{ ...muted, marginTop: "var(--sp-3)" }}>
          Fiscal years covered: <span className="data">{years.length ? years.join(", ") : "none yet"}</span>
        </p>
      </Card>

      <Card title={`Key figures${latestYear ? ` · ${latestYear}` : ""} · consolidated`}
        action={<Link href={`${base}/financials`} style={{ fontSize: "var(--text-xs)", textDecoration: "underline" }}>Financial data</Link>}>
        {history.isError ? <p role="alert" style={muted}>{(history.error as Error).message}</p> : null}
        <table className="ledger-table">
          <caption className="sr-only">Latest key figures</caption>
          <tbody>
            {(history.data?.rows ?? [])
              .map((row) => ({ row, cell: row.cells.at(-1) }))
              .filter(({ cell }) => cell?.fact)
              .map(({ row, cell }) => (
                <tr key={row.concept}>
                  <th scope="row" style={{ textTransform: "none", letterSpacing: 0, fontFamily: "inherit", fontSize: "var(--text-sm)", color: "var(--ink)" }}>
                    {KEY_CONCEPTS.find((c) => c.tag === row.concept)?.label ?? row.concept}
                  </th>
                  <td className="num data">
                    {factFigure(cell!.fact!)}
                    {cell!.fact!.restated ? <span title="Restated in a later Report"> ᴿ</span> : null}
                  </td>
                </tr>
              ))}
          </tbody>
        </table>
        {history.isSuccess && !(history.data?.rows ?? []).some((r) => r.cells.at(-1)?.fact) ? (
          <p style={muted}>No Financial facts are projected for this Company yet.</p>
        ) : null}
      </Card>

      <Card title="Reports by Fiscal year" action={<Link href={`${base}/reports`} style={{ fontSize: "var(--text-xs)", textDecoration: "underline" }}>All Reports</Link>}>
        <ul>
          {list.map((r) => (
            <li key={r.doc_id} className="flex justify-between" style={{ gap: "var(--sp-3)", fontSize: "var(--text-sm)", padding: "var(--sp-1) 0", borderBottom: "1px solid var(--rule-soft)" }}>
              <Link href={`${base}/reports/${r.doc_id}`}>
                <span className="data">{r.fiscal_year ?? "—"}</span> {r.filename ?? r.doc_key}
              </Link>
              <span style={{ color: "var(--ink-soft)", fontSize: "var(--text-xs)" }}>
                {r.link_status === "awaiting_confirmation" ? "Awaiting confirmation" : r.processing_status}
              </span>
            </li>
          ))}
        </ul>
        {reports.isSuccess && list.length === 0 ? <p style={muted}>No Reports filed yet.</p> : null}
      </Card>

      <Card title="Extraction completeness" action={<Link href={`${base}/extraction`} style={{ fontSize: "var(--text-xs)", textDecoration: "underline" }}>Extraction</Link>}>
        {done && latestReady ? (
          <>
            <p className="data" style={{ fontSize: "var(--text-lg)" }}>
              {done.total ? Math.round((100 * done.read) / done.total) : 0}%
            </p>
            <p style={muted}>
              {done.read} of {done.total} Fields of <em>{schema?.name}</em> read from the{" "}
              {latestReady.fiscal_year ?? "latest"} Report
              {done.review ? `; ${done.review} wait for review` : ""}.
            </p>
          </>
        ) : (
          <p style={muted}>{latestReady ? "Counting…" : "No Report is ready to extract from yet."}</p>
        )}
      </Card>

      <Card title="Recent Research sessions" action={<Link href={`${base}/research`} style={{ fontSize: "var(--text-xs)", textDecoration: "underline" }}>Research</Link>}>
        <ul>
          {(sessions.data?.sessions ?? []).slice(0, 5).map((s) => (
            <li key={s.research_session_id} style={{ fontSize: "var(--text-sm)", padding: "var(--sp-1) 0" }}>
              <Link href={`/research/sessions/${s.research_session_id}`}>{s.title}</Link>
              <span style={{ color: "var(--ink-faint)", fontSize: "var(--text-xs)" }}> · {new Date(s.updated_at).toLocaleDateString()}</span>
            </li>
          ))}
        </ul>
        {sessions.isSuccess && (sessions.data?.sessions ?? []).length === 0 ? (
          <p style={muted}>No Research sessions on this Company yet.</p>
        ) : null}
      </Card>

      <Card title="Recent agent activity" action={<Link href={`/activity?company=${companyId}`} style={{ fontSize: "var(--text-xs)", textDecoration: "underline" }}>Agent activity</Link>}>
        <ul>
          {(runs.data?.runs ?? []).map((r) => (
            <li key={r.run_id} style={{ fontSize: "var(--text-sm)", padding: "var(--sp-1) 0" }}>
              <Link href={`/activity/${r.run_id}`}>{r.request.length > 80 ? `${r.request.slice(0, 80)}…` : r.request}</Link>
              <span style={{ color: "var(--ink-faint)", fontSize: "var(--text-xs)" }}> · {r.status.replace(/_/g, " ")}</span>
            </li>
          ))}
        </ul>
        {runs.isSuccess && (runs.data?.runs ?? []).length === 0 ? <p style={muted}>No agent runs on this Company yet.</p> : null}
      </Card>
    </div>
  );
}
