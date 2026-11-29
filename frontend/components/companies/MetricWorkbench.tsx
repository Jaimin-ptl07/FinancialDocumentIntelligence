"use client";

/** Analytics inside a Company (S9, #38): calculate a Metric across its
 *  Fiscal years, or the same year across Companies. Every result shows its
 *  formula, its inputs with their sources, and -- when FDI will not compare
 *  -- the reasons, never a number that should not be read side by side. */

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import type { Basis, Comparison, MetricResult } from "@/lib/api/schema";
import {
  compareCompanies,
  comparePeriods,
  listCompanies,
  listCompanyReports,
  listMetrics,
} from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { RefMark } from "@/components/data/RefMark";
import { Button } from "@/components/ui/Button";

type Mode = "periods" | "companies";

export function MetricWorkbench({
  companyId,
  basis,
  onOpenEvidence,
}: {
  companyId: string;
  basis: Basis;
  onOpenEvidence: (t: EvidenceTarget) => void;
}) {
  const metrics = useQuery({ queryKey: ["metrics"], queryFn: listMetrics, staleTime: 60 * 60_000 });
  const reports = useQuery({ queryKey: ["company-reports", companyId], queryFn: () => listCompanyReports(companyId) });
  const years = [...new Set((reports.data?.reports ?? []).map((r) => r.fiscal_year).filter(Boolean))].sort() as string[];
  const [mode, setMode] = useState<Mode>("periods");
  const [metric, setMetric] = useState("");
  const [pickedYears, setPickedYears] = useState<string[] | null>(null);
  const [peers, setPeers] = useState<string[]>([]);
  const [peerYear, setPeerYear] = useState("");
  const chosenYears = pickedYears ?? years;
  const definition = (metrics.data ?? []).find((m) => m.name === metric);

  const run = useMutation({
    mutationFn: (): Promise<Comparison> =>
      mode === "periods"
        ? comparePeriods({ metric, company_id: companyId, fiscal_years: chosenYears, basis })
        : compareCompanies({ metric, company_ids: [companyId, ...peers], fiscal_year: peerYear || years.at(-1) || "", basis }),
  });

  return (
    <section aria-label="Analytics" style={{ marginTop: "var(--sp-8)" }}>
      <h2 className="display" style={{ fontSize: "var(--text-md)" }}>Analytics</h2>
      <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)", marginTop: "var(--sp-1)" }}>
        Metrics FDI computes itself from Financial facts — the formula and every input are shown.
      </p>
      <form
        className="flex items-end"
        style={{ gap: "var(--sp-4)", flexWrap: "wrap", marginTop: "var(--sp-3)" }}
        onSubmit={(e) => {
          e.preventDefault();
          if (metric) run.mutate();
        }}
      >
        <label style={{ fontSize: "var(--text-xs)" }}>
          <span className="eyebrow">Metric</span>
          <select className="input" value={metric} onChange={(e) => setMetric(e.target.value)} style={{ marginTop: 2 }}>
            <option value="">Choose a Metric…</option>
            {(metrics.data ?? []).map((m) => (
              <option key={m.name} value={m.name}>{m.label}</option>
            ))}
          </select>
        </label>
        <fieldset>
          <legend className="eyebrow">Across</legend>
          <div className="flex" style={{ gap: "var(--sp-1)", marginTop: 2 }}>
            <button type="button" aria-pressed={mode === "periods"} className={mode === "periods" ? "btn btn-primary" : "btn"} onClick={() => setMode("periods")}>Fiscal years</button>
            <button type="button" aria-pressed={mode === "companies"} className={mode === "companies" ? "btn btn-primary" : "btn"} onClick={() => setMode("companies")}>Companies</button>
          </div>
        </fieldset>
        {mode === "periods" ? (
          <fieldset>
            <legend className="eyebrow">Fiscal years</legend>
            <div className="flex" style={{ gap: "var(--sp-2)", marginTop: 2, flexWrap: "wrap" }}>
              {years.map((y) => (
                <label key={y} className="flex items-center data" style={{ gap: 4, fontSize: "var(--text-xs)" }}>
                  <input type="checkbox" checked={chosenYears.includes(y)}
                    onChange={(e) => setPickedYears(e.target.checked ? [...chosenYears, y].sort() : chosenYears.filter((x) => x !== y))} />
                  {y}
                </label>
              ))}
            </div>
          </fieldset>
        ) : (
          <>
            <PeerPicker companyId={companyId} peers={peers} onChange={setPeers} />
            <label style={{ fontSize: "var(--text-xs)" }}>
              <span className="eyebrow">Fiscal year</span>
              <input className="input data" value={peerYear} placeholder={years.at(-1) ?? "FY2025-26"}
                onChange={(e) => setPeerYear(e.target.value)} style={{ marginTop: 2, width: "12ch" }} />
            </label>
          </>
        )}
        <Button variant="primary" type="submit" disabled={!metric || run.isPending || (mode === "companies" && peers.length === 0)}>
          {run.isPending ? "Calculating" : "Calculate"}
        </Button>
      </form>
      {definition ? (
        <p className="data" style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", marginTop: "var(--sp-2)" }}>
          {definition.label} = {definition.formula}
          {definition.description ? <span style={{ display: "block", fontFamily: "var(--font-body)" }}>{definition.description}</span> : null}
        </p>
      ) : null}
      {run.isError ? <p role="alert" style={{ marginTop: "var(--sp-2)" }}>{(run.error as Error).message}</p> : null}
      {run.data ? <ComparisonView comparison={run.data} onOpenEvidence={onOpenEvidence} /> : null}
    </section>
  );
}

function PeerPicker({ companyId, peers, onChange }: { companyId: string; peers: string[]; onChange: (ids: string[]) => void }) {
  const companies = useQuery({ queryKey: ["companies", ""], queryFn: () => listCompanies() });
  const others = (companies.data?.companies ?? []).filter((c) => c.id !== companyId);
  return (
    <label style={{ fontSize: "var(--text-xs)" }}>
      <span className="eyebrow">Compare with</span>
      <select multiple className="input" value={peers} style={{ marginTop: 2, minWidth: "16rem", height: "5.5em" }}
        onChange={(e) => onChange([...e.target.selectedOptions].map((o) => o.value))}>
        {others.map((c) => (
          <option key={c.id} value={c.id}>{c.name}</option>
        ))}
      </select>
    </label>
  );
}

export function ComparisonView({ comparison, onOpenEvidence }: { comparison: Comparison; onOpenEvidence: (t: EvidenceTarget) => void }) {
  const notComparable = comparison.comparisons.filter((v) => !v.comparable);
  return (
    <div style={{ marginTop: "var(--sp-4)" }}>
      {notComparable.length > 0 ? (
        <div role="note" style={{ padding: "var(--sp-3)", border: "1px dashed var(--rule)", background: "var(--flag-wash)", marginBottom: "var(--sp-3)" }}>
          <div className="eyebrow">Not comparable</div>
          <ul style={{ fontSize: "var(--text-sm)", marginTop: "var(--sp-1)" }}>
            {notComparable.flatMap((v) => v.reasons).map((r, i) => <li key={i}>{r}</li>)}
          </ul>
        </div>
      ) : null}
      {comparison.comparisons.flatMap((v) => v.warnings).length > 0 ? (
        <ul style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", marginBottom: "var(--sp-2)" }}>
          {comparison.comparisons.flatMap((v) => v.warnings).map((w, i) => <li key={i}>Note: {w}</li>)}
        </ul>
      ) : null}
      <div style={{ display: "grid", gap: "var(--sp-3)", gridTemplateColumns: "repeat(auto-fit, minmax(18rem, 1fr))" }}>
        {comparison.results.map((r) => (
          <MetricCard key={`${r.company_id}:${r.fiscal_year}`} result={r} onOpenEvidence={onOpenEvidence} />
        ))}
      </div>
    </div>
  );
}

export function MetricCard({ result: r, onOpenEvidence }: { result: MetricResult; onOpenEvidence: (t: EvidenceTarget) => void }) {
  const ok = r.status === "ok";
  return (
    <article className="sheet-flat" style={{ padding: "var(--sp-3) var(--sp-4)" }} aria-label={`${r.metric} ${r.fiscal_year}`}>
      <div className="flex items-baseline justify-between">
        <span className="data" style={{ fontSize: "var(--text-xs)" }}>{r.fiscal_year} · {r.basis}</span>
        <span className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>{r.status.replace(/_/g, " ")}</span>
      </div>
      <p className="data" style={{ fontSize: "var(--text-lg)", marginTop: "var(--sp-1)", textDecoration: ok ? undefined : "underline dotted" }}>
        {r.value !== null ? `${r.value}${r.unit === "percent" ? "%" : r.unit === "ratio" ? "×" : ` ${r.unit}`}` : "—"}
      </p>
      <p className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>{r.formula}</p>
      <table className="ledger-table" style={{ marginTop: "var(--sp-2)" }}>
        <caption className="sr-only">Inputs</caption>
        <thead><tr><th scope="col">Input</th><th scope="col" className="num">Value</th><th scope="col"><span className="sr-only">Source</span></th></tr></thead>
        <tbody>
          {r.inputs.map((i) => (
            <tr key={`${i.name}:${i.fiscal_year}`}>
              <td style={{ fontSize: "var(--text-xs)" }}>{i.name.replace(/_/g, " ")} <span className="data" style={{ color: "var(--ink-faint)" }}>{i.concept} {i.fiscal_year}</span></td>
              <td className="num data" style={{ fontSize: "var(--text-xs)" }}>{i.value ?? "—"} {i.value ? i.unit : ""}</td>
              <td>
                {i.evidence_ids[0] ? (
                  <RefMark page={null} label={`Show ${i.name} ${i.fiscal_year} on its page`}
                    onClick={() => onOpenEvidence({ evidence_id: i.evidence_ids[0], label: `${i.name.replace(/_/g, " ")}, ${i.fiscal_year}` })} />
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {r.reasons.length ? (
        <ul style={{ fontSize: "var(--text-xs)", marginTop: "var(--sp-2)" }}>
          {r.reasons.map((x, i) => <li key={i}>Why not: {x}</li>)}
        </ul>
      ) : null}
      {r.warnings.length ? (
        <ul style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", marginTop: "var(--sp-1)" }}>
          {r.warnings.map((x, i) => <li key={i}>Note: {x}</li>)}
        </ul>
      ) : null}
    </article>
  );
}
