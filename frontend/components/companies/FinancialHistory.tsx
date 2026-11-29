"use client";

/** A Company's financial history (S9, #38): a Fiscal-year table for chosen
 *  Concepts and basis, restated figures marked with their original value
 *  reachable, every figure one click from its page -- and, beneath, the
 *  analytics view that calculates Metrics across years or Companies with
 *  formula, inputs, sources and any `not_comparable` reasons shown. */

import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import type { Basis, Fact } from "@/lib/api/schema";
import { getFinancialHistory, listMetrics } from "@/lib/api/v1client";
import { conceptsFromMetrics, factFigure, KEY_CONCEPTS } from "@/lib/concepts";
import type { EvidenceTarget } from "@/lib/evidence";
import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { RefMark } from "@/components/data/RefMark";
import { Panels } from "@/components/shell/Panels";
import { MetricWorkbench } from "./MetricWorkbench";
import { Button } from "@/components/ui/Button";

export function factTarget(fact: Fact, label: string): EvidenceTarget {
  const o = fact.selected;
  return {
    evidence_id: o?.evidence_id ?? fact.evidence_ids[0] ?? null,
    doc_id: o?.doc_id ?? null,
    page: o?.page ?? null,
    label,
  };
}

export function FinancialHistory({ companyId }: { companyId: string }) {
  const [basis, setBasis] = useState<Basis>("consolidated");
  const [chosen, setChosen] = useState<string[]>(KEY_CONCEPTS.map((c) => c.tag));
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);
  const [panel, setPanel] = useState("table");
  const metrics = useQuery({ queryKey: ["metrics"], queryFn: listMetrics, staleTime: 60 * 60_000 });
  const options = useMemo(() => conceptsFromMetrics(metrics.data ?? []), [metrics.data]);
  const label = (tag: string) => options.find((o) => o.tag === tag)?.label ?? tag;

  const history = useQuery({
    queryKey: ["history", companyId, chosen, basis],
    queryFn: () => getFinancialHistory(companyId, chosen, basis),
    enabled: chosen.length > 0,
  });

  const open = (target: EvidenceTarget) => {
    setEvidence(target);
    setPanel("evidence");
  };

  return (
    <Panels
      label="Financial data"
      active={panel}
      onActivate={setPanel}
      panels={[
        {
          id: "table",
          label: "History & analytics",
          content: (
            <div style={{ overflowY: "auto", padding: "var(--sp-5) var(--sp-6)" }}>
              <div className="flex items-end" style={{ gap: "var(--sp-5)", flexWrap: "wrap" }}>
                <fieldset>
                  <legend className="eyebrow">Basis</legend>
                  <div className="flex" style={{ gap: "var(--sp-1)", marginTop: "var(--sp-1)" }}>
                    {(["consolidated", "standalone"] as const).map((b) => (
                      <button key={b} type="button" aria-pressed={basis === b}
                        className={basis === b ? "btn btn-primary" : "btn"} onClick={() => setBasis(b)}>
                        {b === "consolidated" ? "Consolidated" : "Standalone"}
                      </button>
                    ))}
                  </div>
                </fieldset>
                <ConceptPicker options={options} chosen={chosen} onChange={setChosen} />
              </div>

              {history.isError ? (
                <p role="alert" style={{ marginTop: "var(--sp-4)" }}>{(history.error as Error).message}</p>
              ) : null}

              <div style={{ overflowX: "auto", marginTop: "var(--sp-4)" }}>
                <table className="ledger-table sheet">
                  <caption className="sr-only">Financial history, {basis}</caption>
                  <thead>
                    <tr>
                      <th scope="col">Concept</th>
                      {(history.data?.fiscal_years ?? []).map((y) => (
                        <th key={y} scope="col" className="num">{y}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {(history.data?.rows ?? []).map((row) => (
                      <tr key={row.concept}>
                        <th scope="row" style={{ textTransform: "none", letterSpacing: 0, fontFamily: "inherit", fontSize: "var(--text-sm)", color: "var(--ink)" }}>
                          {label(row.concept)}
                          <span className="data" style={{ display: "block", fontSize: "var(--text-2xs)", color: "var(--ink-faint)" }}>{row.concept}</span>
                        </th>
                        {row.cells.map((cell) => (
                          <td key={cell.fiscal_year} className="num">
                            {cell.fact ? (
                              <FactCell fact={cell.fact} label={`${label(row.concept)}, ${cell.fiscal_year}`}
                                active={evidence?.evidence_id === factTarget(cell.fact, "").evidence_id}
                                onOpen={open} />
                            ) : (
                              <span title={cell.gap ?? undefined} style={{ color: "var(--ink-faint)" }}>—</span>
                            )}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", marginTop: "var(--sp-2)" }}>
                ᴿ marks a figure a later Report restated; open it to see the value first printed.
              </p>

              <MetricWorkbench companyId={companyId} basis={basis} onOpenEvidence={open} />
            </div>
          ),
        },
        {
          id: "evidence",
          label: "Evidence",
          width: "wide",
          content: <EvidencePanel target={evidence} companyId={companyId} onClose={evidence ? () => setEvidence(null) : undefined} />,
        },
      ]}
    />
  );
}

export function FactCell({ fact, label, active, onOpen }: {
  fact: Fact; label: string; active: boolean; onOpen: (t: EvidenceTarget) => void;
}) {
  const [showOriginal, setShowOriginal] = useState(false);
  const target = factTarget(fact, label);
  const original = fact.restatement?.original;
  return (
    <span style={{ display: "inline-flex", flexDirection: "column", alignItems: "flex-end", gap: 2 }}>
      <span className="flex items-baseline" style={{ gap: "var(--sp-1)" }}>
        <span className="data" style={{ fontWeight: fact.validation === "passed" ? 500 : 400 }}>
          {factFigure(fact)}
        </span>
        {fact.restated ? (
          <button type="button" className="data" aria-expanded={showOriginal}
            aria-label={`${label} was restated; show the original`}
            onClick={() => setShowOriginal(!showOriginal)}
            style={{ fontSize: "var(--text-2xs)", textDecoration: "underline", cursor: "pointer", background: "transparent" }}>
            ᴿ
          </button>
        ) : null}
        {target.evidence_id || target.doc_id ? (
          <RefMark page={target.page ?? null} active={active} label={`Show ${label} on its page`} onClick={() => onOpen(target)} />
        ) : null}
      </span>
      {showOriginal && original ? (
        <span style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)", textAlign: "right" }}>
          First printed {factFigure(original)} in the {original.report_fiscal_year} Report
          {fact.restatement?.difference ? ` (difference ${fact.restatement.difference})` : ""}
          {original.evidence_id ? (
            <>
              {" "}
              <RefMark page={original.page ?? null} label={`Show the original ${label} on its page`}
                onClick={() => onOpen({ evidence_id: original.evidence_id, doc_id: original.doc_id, page: original.page, label: `${label} (as first printed)` })} />
            </>
          ) : null}
        </span>
      ) : null}
    </span>
  );
}

function ConceptPicker({ options, chosen, onChange }: {
  options: { tag: string; label: string }[]; chosen: string[]; onChange: (tags: string[]) => void;
}) {
  const [adding, setAdding] = useState("");
  const remaining = options.filter((o) => !chosen.includes(o.tag));
  return (
    <div style={{ flex: 1, minWidth: "18rem" }}>
      <span className="eyebrow">Concepts</span>
      <ul className="flex" style={{ gap: "var(--sp-1)", flexWrap: "wrap", marginTop: "var(--sp-1)" }}>
        {chosen.map((tag) => (
          <li key={tag}>
            <Button style={{ padding: "0 var(--sp-2)", fontSize: "var(--text-xs)" }} aria-label={`Remove ${options.find((o) => o.tag === tag)?.label ?? tag}`}
              onClick={() => onChange(chosen.filter((t) => t !== tag))}>
              {options.find((o) => o.tag === tag)?.label ?? tag} <span aria-hidden="true">✕</span>
            </Button>
          </li>
        ))}
        <li>
          <label className="sr-only" htmlFor="add-concept">Add a Concept</label>
          <select id="add-concept" className="input" value={adding} style={{ width: "auto", padding: "0 var(--sp-2)" }}
            onChange={(e) => {
              if (e.target.value) onChange([...chosen, e.target.value]);
              setAdding("");
            }}>
            <option value="">Add a Concept…</option>
            {remaining.map((o) => (
              <option key={o.tag} value={o.tag}>{o.label} ({o.tag})</option>
            ))}
          </select>
        </li>
      </ul>
    </div>
  );
}
