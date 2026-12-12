"use client";

/** A Company's Financials tab (ADR-0028): a statement table, Concepts down
 *  the side and Fiscal years across (newest first), on the chosen basis and
 *  in the reader's units. Every figure is the link to its Evidence, which
 *  opens in a side sheet; a restated figure keeps the value first printed one
 *  click away. `?concept=<tag>` selects a row, so an answer can link here.
 *  Beneath it, the metric calculator shows formula, inputs and sources. */

import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";

import { EvidenceSheet } from "@/components/companies/EvidenceSheet";
import { Segmented } from "@/components/companies/Segmented";
import { SourceButton } from "@/components/companies/SourceButton";
import { buttonClass } from "@/components/ui/Button";
import { cn } from "@/components/ui/cn";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/Feedback";
import { Select } from "@/components/ui/Select";
import { Skeleton } from "@/components/ui/Skeleton";
import type { Basis, Fact } from "@/lib/api/schema";
import { getFinancialHistory, listMetrics } from "@/lib/api/v1client";
import { type NumberStyle, factRupees, fiscalYearStart, shownFigure } from "@/lib/companyFigures";
import { conceptsFromMetrics, factFigure, KEY_CONCEPTS } from "@/lib/concepts";
import type { EvidenceTarget } from "@/lib/evidence";
import { MONEY_SCALES, type MoneyScale, formatFiscalYear, formatMoney } from "@/lib/format";
import { useNumberPreferences } from "@/lib/preferences";
import { MetricWorkbench } from "./MetricWorkbench";

export const BASES: readonly { value: Basis; label: string }[] = [
  { value: "consolidated", label: "Consolidated" },
  { value: "standalone", label: "Standalone" },
];

export const UNIT_OPTIONS: readonly { value: MoneyScale; label: string }[] = (
  ["crore", "lakh", "million"] as const
).map((value) => ({ value, label: MONEY_SCALES[value].name }));

export function factTarget(fact: Fact, label: string): EvidenceTarget {
  const o = fact.selected;
  return {
    evidence_id: o?.evidence_id ?? fact.evidence_ids[0] ?? null,
    doc_id: o?.doc_id ?? null,
    page: o?.page ?? null,
    label,
  };
}

const TH = "whitespace-nowrap px-3 py-2 text-xs font-medium text-fg-muted";

export function FinancialHistory({ companyId }: { companyId: string }) {
  const selected = useSearchParams().get("concept")?.trim().toUpperCase() || null;
  const [prefs, setPrefs] = useNumberPreferences();
  const [basis, setBasis] = useState<Basis>("consolidated");
  const [picked, setPicked] = useState<string[]>(KEY_CONCEPTS.map((c) => c.tag));
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);
  // A Concept a link asks for is always in the table, first.
  const chosen = useMemo(
    () => (selected && !picked.includes(selected) ? [selected, ...picked] : picked),
    [selected, picked],
  );

  const metrics = useQuery({ queryKey: ["metrics"], queryFn: listMetrics, staleTime: 60 * 60_000 });
  const options = useMemo(() => conceptsFromMetrics(metrics.data ?? []), [metrics.data]);
  const label = (tag: string) => options.find((o) => o.tag === tag)?.label ?? tag;
  const remaining = options.filter((o) => !chosen.includes(o.tag));

  const history = useQuery({
    queryKey: ["history", companyId, chosen, basis],
    queryFn: () => getFinancialHistory(companyId, chosen, basis),
    enabled: chosen.length > 0,
  });
  // Newest Fiscal year first: it sits beside the Concept, as a Report prints it.
  const years = useMemo(
    () => [...(history.data?.fiscal_years ?? [])].sort((a, b) => fiscalYearStart(b) - fiscalYearStart(a)),
    [history.data],
  );
  const rows = history.data?.rows ?? [];
  const hasFigures = rows.some((r) => r.cells.some((c) => c.fact));

  const selectedRow = useRef<HTMLTableRowElement>(null);
  const loaded = history.isSuccess;
  useEffect(() => {
    if (selected && loaded) selectedRow.current?.scrollIntoView({ block: "center" });
  }, [selected, loaded]);

  const scaleUnit = `₹ ${MONEY_SCALES[prefs.scale].unit}`;

  return (
    <div className="flex flex-col gap-6 p-6 lg:p-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h2 className="text-base font-semibold text-fg">Financials</h2>
          <p className="mt-1 text-sm text-fg-muted">
            Figures as the reports print them, by fiscal year. Select any figure to see the page it came from.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-4">
          <Segmented label="Basis" value={basis} onChange={setBasis} options={BASES} />
          <Segmented label="Units" value={prefs.scale} onChange={(scale) => setPrefs({ scale })} options={UNIT_OPTIONS} />
        </div>
      </div>

      {history.isError ? (
        <ErrorState
          title="The financial history did not load"
          error={history.error}
          onRetry={() => void history.refetch()}
          retrying={history.isRefetching}
        />
      ) : null}

      {chosen.length === 0 ? (
        <EmptyState
          title="No concepts in the table"
          description="Add a concept below to see its figures by fiscal year."
        />
      ) : history.isPending ? (
        <TableSkeleton />
      ) : history.isSuccess && years.length === 0 ? (
        <EmptyState
          title="No figures yet"
          description="Figures appear here once one of this company's reports has been processed."
          action={
            <Link href={`/companies/${companyId}/reports`} className={buttonClass("primary")}>
              Go to reports
            </Link>
          }
        />
      ) : history.isSuccess ? (
        <section aria-label="Statement" className="rounded-lg border border-line bg-surface-1">
          <div className="overflow-x-auto">
            <table className="w-full border-collapse">
              <caption className="sr-only">
                Financial history, {basis}, in {scaleUnit}
              </caption>
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className={cn(TH, "text-left")}>
                    Concept
                    <span className="ml-2 font-normal text-fg-subtle">{scaleUnit} unless marked</span>
                  </th>
                  {years.map((y) => (
                    <th key={y} scope="col" className={cn(TH, "tabular text-right")}>
                      {formatFiscalYear(y)}
                    </th>
                  ))}
                  <th scope="col" className={cn(TH, "w-10")}>
                    <span className="sr-only">Remove</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => {
                  const isSelected = row.concept === selected;
                  const name = label(row.concept);
                  return (
                    <tr
                      key={row.concept}
                      ref={isSelected ? selectedRow : undefined}
                      aria-current={isSelected ? "true" : undefined}
                      className={cn(
                        "group/row border-b border-line last:border-b-0",
                        isSelected ? "bg-accent-subtle" : "hover:bg-surface-2",
                      )}
                    >
                      <th scope="row" className="px-3 py-2.5 text-left align-top text-sm font-medium text-fg">
                        {name}
                        <span className="ml-2 font-mono text-xs font-normal text-fg-subtle">{row.concept}</span>
                      </th>
                      {years.map((y) => {
                        const cell = row.cells.find((c) => c.fiscal_year === y);
                        return (
                          <td key={y} className="px-3 py-2.5 text-right align-top text-sm">
                            {cell?.fact ? (
                              <FactCell
                                fact={cell.fact}
                                label={`${name}, ${formatFiscalYear(y)}`}
                                active={evidence !== null && evidence.evidence_id === factTarget(cell.fact, "").evidence_id}
                                onOpen={setEvidence}
                                numbers={prefs}
                              />
                            ) : (
                              <span title={cell?.gap ?? "Not reported"} className="text-fg-subtle">
                                <span aria-hidden="true">—</span>
                                <span className="sr-only">{cell?.gap ?? "Not reported"}</span>
                              </span>
                            )}
                          </td>
                        );
                      })}
                      <td className="px-1 py-2 text-right align-top">
                        <button
                          type="button"
                          aria-label={`Remove ${name}`}
                          title={`Remove ${name}`}
                          onClick={() => setPicked(chosen.filter((t) => t !== row.concept))}
                          className="transition-ui focus-ring inline-flex size-6 items-center justify-center rounded-sm text-fg-subtle opacity-0 hover:bg-surface-3 hover:text-fg focus-visible:opacity-100 group-hover/row:opacity-100"
                        >
                          <X aria-hidden="true" className="size-3.5" />
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-3 py-2">
            <div className="w-64 max-w-full">
              <Select
                label="Add a concept"
                hideLabel
                value=""
                onChange={(e) => {
                  if (e.target.value) setPicked([...chosen, e.target.value]);
                }}
              >
                <option value="">Add a concept…</option>
                {remaining.map((o) => (
                  <option key={o.tag} value={o.tag}>
                    {o.label} ({o.tag})
                  </option>
                ))}
              </Select>
            </div>
            <p className="text-xs text-fg-muted">
              {hasFigures
                ? "“Restated” marks a figure a later report changed; select it to see the value first printed."
                : "No figures on this basis in the reports read so far."}
            </p>
          </div>
        </section>
      ) : null}

      <MetricWorkbench companyId={companyId} basis={basis} onOpenEvidence={setEvidence} />

      <EvidenceSheet target={evidence} companyId={companyId} onClose={() => setEvidence(null)} />
    </div>
  );
}

function TableSkeleton() {
  return (
    <div aria-busy="true" className="flex flex-col gap-4 rounded-lg border border-line bg-surface-1 p-4">
      <span className="sr-only">Loading the financial history</span>
      {[0, 1, 2, 3, 4, 5].map((i) => (
        <div key={i} className="flex items-center justify-between gap-6">
          <Skeleton width="14rem" height="1rem" />
          <Skeleton width="40%" height="1rem" />
        </div>
      ))}
    </div>
  );
}

const DEFAULT_STYLE: NumberStyle = { scale: "crore", negatives: "parentheses" };

/** One figure in the table. The figure itself opens its Evidence. */
export function FactCell({
  fact,
  label,
  active,
  onOpen,
  numbers = DEFAULT_STYLE,
}: {
  fact: Fact;
  label: string;
  active: boolean;
  onOpen: (t: EvidenceTarget) => void;
  numbers?: NumberStyle;
}) {
  const [showOriginal, setShowOriginal] = useState(false);
  const target = factTarget(fact, label);
  const original = fact.restatement?.original;
  const shown = shownFigure(fact, numbers);
  const tone = shown.negative && numbers.negatives === "minus" ? "text-negative" : "text-fg";
  const difference = Number(fact.restatement?.difference);
  return (
    <span className="inline-flex flex-col items-end gap-1">
      <span className="inline-flex items-center gap-1.5">
        {fact.restated ? (
          <button
            type="button"
            aria-expanded={showOriginal}
            aria-label={`${label} was restated; show the original`}
            onClick={() => setShowOriginal(!showOriginal)}
            className="transition-ui focus-ring rounded-sm border border-line px-1 text-xs text-fg-muted hover:border-line-strong hover:text-fg"
          >
            Restated
          </button>
        ) : null}
        {target.evidence_id || target.doc_id ? (
          <button
            type="button"
            aria-pressed={active}
            title={`Show ${label} on its page${target.page ? ` (p. ${target.page})` : ""}`}
            onClick={() => onOpen(target)}
            className={cn(
              "transition-ui focus-ring tabular -mx-1 rounded-sm px-1 underline decoration-line-strong decoration-dotted underline-offset-4 hover:bg-accent-subtle hover:text-accent hover:decoration-accent",
              active ? "bg-accent-subtle text-accent decoration-accent" : tone,
            )}
          >
            {shown.figure}
            <span className="sr-only">. Show {label} on its page</span>
          </button>
        ) : (
          <span className={cn("tabular", tone)}>{shown.figure}</span>
        )}
      </span>
      {showOriginal && original ? (
        <span className="flex max-w-56 flex-wrap items-center justify-end gap-x-1.5 gap-y-1 text-right text-xs text-fg-muted">
          <span>
            First printed {originalFigure(original, numbers)} in the {formatFiscalYear(original.report_fiscal_year)} Report
            {Number.isFinite(difference) && difference !== 0 ? ` (difference ${formatMoney(difference, numbers)})` : ""}
          </span>
          {original.evidence_id ? (
            <SourceButton
              page={original.page}
              label={`Show the original ${label} on its page`}
              onClick={() =>
                onOpen({
                  evidence_id: original.evidence_id,
                  doc_id: original.doc_id,
                  page: original.page,
                  label: `${label} (as first printed)`,
                })
              }
            />
          ) : null}
        </span>
      ) : null}
    </span>
  );
}

/** The value first printed, always with its unit (it stands alone in a sentence). */
function originalFigure(original: Pick<Fact, "value" | "printed" | "unit" | "normalised">, style: NumberStyle) {
  const rupees = factRupees(original);
  return rupees === null ? factFigure(original) : formatMoney(rupees, style);
}
