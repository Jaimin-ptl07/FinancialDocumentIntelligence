"use client";

/** The metric calculator on a Company's Financials tab: calculate a Metric
 *  across its Fiscal years, or the same year across Companies. Every result
 *  shows its formula, its inputs with their sources, and -- when FDI will not
 *  compare -- the reasons, never a number that should not be read side by
 *  side. */

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Segmented } from "@/components/companies/Segmented";
import { SourceButton } from "@/components/companies/SourceButton";
import { Button } from "@/components/ui/Button";
import { ErrorState } from "@/components/ui/Feedback";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import { StatusPill } from "@/components/ui/StatusPill";
import type { Basis, Comparison, MetricResult } from "@/lib/api/schema";
import {
  compareCompanies,
  comparePeriods,
  listCompanies,
  listCompanyReports,
  listMetrics,
} from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { formatFiscalYear, formatMoney } from "@/lib/format";
import { useNumberPreferences } from "@/lib/preferences";

type Mode = "periods" | "companies";

const MODES: readonly { value: Mode; label: string }[] = [
  { value: "periods", label: "Fiscal years" },
  { value: "companies", label: "Companies" },
];

const words = (name: string) => name.replace(/_/g, " ");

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
    <section aria-label="Analytics" className="rounded-lg border border-line bg-surface-1">
      <div className="border-b border-line px-4 py-3">
        <h2 className="text-base font-semibold text-fg">Calculate a metric</h2>
        <p className="mt-0.5 text-sm text-fg-muted">
          Ratios and growth computed from the figures above. The formula and every input are shown with their sources.
        </p>
      </div>
      <form
        className="flex flex-wrap items-end gap-x-5 gap-y-4 px-4 py-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (metric) run.mutate();
        }}
      >
        <div className="w-60 max-w-full">
          <Select label="Metric" value={metric} onChange={(e) => setMetric(e.target.value)}>
            <option value="">Choose a metric…</option>
            {(metrics.data ?? []).map((m) => (
              <option key={m.name} value={m.name}>
                {m.label}
              </option>
            ))}
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <span aria-hidden="true" className="text-xs font-medium text-fg-muted">
            Across
          </span>
          <Segmented label="Across" hideLabel value={mode} onChange={setMode} options={MODES} />
        </div>
        {mode === "periods" ? (
          <fieldset className="flex flex-col gap-1">
            <legend className="text-xs font-medium text-fg-muted">Fiscal years</legend>
            <div className="flex min-h-8 flex-wrap items-center gap-x-4 gap-y-1">
              {years.length === 0 ? <span className="text-sm text-fg-subtle">No reports with a fiscal year yet</span> : null}
              {years.map((y) => (
                <label key={y} className="tabular flex items-center gap-1.5 text-sm text-fg">
                  <input
                    type="checkbox"
                    className="size-4"
                    checked={chosenYears.includes(y)}
                    onChange={(e) => setPickedYears(e.target.checked ? [...chosenYears, y].sort() : chosenYears.filter((x) => x !== y))}
                  />
                  {formatFiscalYear(y)}
                </label>
              ))}
            </div>
          </fieldset>
        ) : (
          <>
            <PeerPicker companyId={companyId} peers={peers} onChange={setPeers} />
            <div className="w-36">
              <Input
                label="Fiscal year"
                className="tabular"
                value={peerYear}
                placeholder={years.at(-1) ?? "FY2025-26"}
                onChange={(e) => setPeerYear(e.target.value)}
              />
            </div>
          </>
        )}
        <Button
          type="submit"
          disabled={!metric || (mode === "companies" && peers.length === 0)}
          busy={run.isPending}
          busyLabel="Calculating"
        >
          Calculate
        </Button>
      </form>
      {definition ? (
        <p className="border-t border-line px-4 py-3 text-sm text-fg-muted">
          <span className="font-medium text-fg">{definition.label}</span> = {definition.formula}
          {definition.description ? <span className="mt-0.5 block text-xs">{definition.description}</span> : null}
        </p>
      ) : null}
      {run.isError ? (
        <div className="border-t border-line p-4">
          <ErrorState title="The metric was not calculated" error={run.error} onRetry={() => run.mutate()} retrying={run.isPending} />
        </div>
      ) : null}
      {run.data ? (
        <div className="border-t border-line p-4">
          <ComparisonView comparison={run.data} onOpenEvidence={onOpenEvidence} />
        </div>
      ) : null}
    </section>
  );
}

function PeerPicker({ companyId, peers, onChange }: { companyId: string; peers: string[]; onChange: (ids: string[]) => void }) {
  const companies = useQuery({ queryKey: ["companies", ""], queryFn: () => listCompanies() });
  const others = (companies.data?.companies ?? []).filter((c) => c.id !== companyId);
  return (
    <div className="w-72 max-w-full">
      <Select
        label="Compare with"
        multiple
        className="h-24"
        value={peers}
        hint="Hold Ctrl or Cmd to choose several"
        onChange={(e) => onChange([...e.target.selectedOptions].map((o) => o.value))}
      >
        {others.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name}
          </option>
        ))}
      </Select>
    </div>
  );
}

export function ComparisonView({ comparison, onOpenEvidence }: { comparison: Comparison; onOpenEvidence: (t: EvidenceTarget) => void }) {
  const notComparable = comparison.comparisons.filter((v) => !v.comparable);
  const warnings = comparison.comparisons.flatMap((v) => v.warnings);
  return (
    <div className="flex flex-col gap-3">
      {notComparable.length > 0 ? (
        <div role="note" className="rounded-md border border-warning-line bg-warning-subtle p-3 text-sm text-fg">
          <p className="font-medium">Not comparable</p>
          <ul className="mt-1 list-disc pl-5 text-fg-muted">
            {notComparable.flatMap((v) => v.reasons).map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {warnings.length > 0 ? (
        <ul className="text-xs text-fg-muted">
          {warnings.map((w, i) => (
            <li key={i}>Note: {w}</li>
          ))}
        </ul>
      ) : null}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
        {comparison.results.map((r) => (
          <MetricCard key={`${r.company_id}:${r.fiscal_year}`} result={r} onOpenEvidence={onOpenEvidence} />
        ))}
      </div>
    </div>
  );
}

/** A value with its unit, as the Metric's kind asks: a percentage to one
 *  decimal, a ratio to two, an amount in the reader's units. */
function useValueFormat() {
  const [prefs] = useNumberPreferences();
  return (value: string | null, unit: string, normalised: string | null) => {
    if (value === null) return null;
    const n = Number(value);
    if (!Number.isFinite(n)) return value;
    if (unit === "percent") return `${n.toFixed(1)}%`;
    if (unit === "ratio") return `${n.toFixed(2)}×`;
    const rupees = normalised === null ? NaN : Number(normalised);
    if (Number.isFinite(rupees)) return formatMoney(rupees, prefs);
    return `${new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 }).format(n)} ${unit}`;
  };
}

export function MetricCard({ result: r, onOpenEvidence }: { result: MetricResult; onOpenEvidence: (t: EvidenceTarget) => void }) {
  const ok = r.status === "ok";
  const format = useValueFormat();
  return (
    <article aria-label={`${words(r.metric)} ${r.fiscal_year}`} className="flex flex-col gap-3 rounded-md border border-line bg-surface-1 p-4">
      <header className="flex items-center justify-between gap-2">
        <span className="tabular text-sm font-medium text-fg">
          {formatFiscalYear(r.fiscal_year)}
          <span className="ml-2 font-normal text-fg-muted">{r.basis}</span>
        </span>
        <StatusPill tone={ok ? "positive" : "warning"}>{ok ? "Calculated" : words(r.status)}</StatusPill>
      </header>
      <div>
        <p className="tabular text-lg font-semibold text-fg">
          {format(r.value, r.unit, r.normalised) ?? <span className="text-sm font-normal text-fg-subtle">Not calculated</span>}
        </p>
        <p className="mt-0.5 text-xs text-fg-muted">{r.formula}</p>
      </div>
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">Inputs</caption>
        <thead>
          <tr className="border-b border-line">
            <th scope="col" className="py-1.5 text-left text-xs font-medium text-fg-muted">Input</th>
            <th scope="col" className="py-1.5 text-right text-xs font-medium text-fg-muted">Value</th>
            <th scope="col" className="w-16 py-1.5">
              <span className="sr-only">Source</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {r.inputs.map((i) => (
            <tr key={`${i.name}:${i.fiscal_year}`} className="border-b border-line last:border-b-0">
              <td className="py-1.5 pr-2 text-fg">
                {words(i.name)}
                <span className="ml-1.5 text-xs text-fg-subtle">
                  <span className="font-mono">{i.concept}</span> {formatFiscalYear(i.fiscal_year)}
                </span>
              </td>
              <td className="tabular whitespace-nowrap py-1.5 text-right text-fg">
                {format(i.value, i.unit, i.normalised) ?? <span className="text-fg-subtle">Missing</span>}
              </td>
              <td className="py-1.5 pl-3 text-right">
                {i.evidence_ids[0] ? (
                  <SourceButton
                    page={null}
                    label={`Show ${i.name} ${i.fiscal_year} on its page`}
                    onClick={() => onOpenEvidence({ evidence_id: i.evidence_ids[0], label: `${words(i.name)}, ${i.fiscal_year}` })}
                  />
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {r.reasons.length ? (
        <ul className="text-xs text-fg">
          {r.reasons.map((x, i) => (
            <li key={i}>Why not: {x}</li>
          ))}
        </ul>
      ) : null}
      {r.warnings.length ? (
        <ul className="text-xs text-fg-muted">
          {r.warnings.map((x, i) => (
            <li key={i}>Note: {x}</li>
          ))}
        </ul>
      ) : null}
    </article>
  );
}
