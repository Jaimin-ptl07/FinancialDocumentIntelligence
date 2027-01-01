"use client";

/** A Company's Overview tab (ADR-0028, plan decision 6): the headline
 *  figures -- revenue, profit after tax, EBITDA margin, PAT margin -- each
 *  with its Fiscal year, its change on the year before, its trend and the
 *  link to its source; then the latest Reports and the recent Research.
 *
 *  Nothing here is estimated. A figure the Reports do not give says so; a
 *  margin is the backend's own Metric (formula shown), and is absent when
 *  either of its inputs is missing for that year and basis. */

import { type UseQueryResult, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Upload } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { reportName } from "@/components/companies/CompanyFilings";
import { companyReportsQuery, useListState, useReportChanged } from "@/components/companies/companyReports";
import { EvidenceSheet } from "@/components/companies/EvidenceSheet";
import { useFilingUploadDrawer } from "@/components/companies/FilingUploads";
import { BASES, factTarget } from "@/components/companies/FinancialHistory";
import { Segmented } from "@/components/companies/Segmented";
import { SourceButton } from "@/components/companies/SourceButton";
import { Outdated, ReportProcessing } from "@/components/processing/ReportProcessing";
import { Button, buttonClass } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/Feedback";
import { Skeleton } from "@/components/ui/Skeleton";
import { StatCard, type StatChange } from "@/components/ui/StatCard";
import { StatusPill } from "@/components/ui/StatusPill";
import type { Basis, CompanyReport, History, MetricResult } from "@/lib/api/schema";
import { calculateMetric, getFinancialHistory, listConversations } from "@/lib/api/v1client";
import {
  type FigureSeries,
  type NumberStyle,
  firstReported,
  fiscalYearStart,
  latestPoint,
  metricSeries,
  moneyMovement,
  pointsMovement,
  priorPoint,
  shownFigure,
} from "@/lib/companyFigures";
import type { EvidenceTarget } from "@/lib/evidence";
import { groupByFiscalYear, needsConfirmation } from "@/lib/filings";
import { formatDateTime, formatFiscalYear, formatRelative } from "@/lib/format";
import { useNumberPreferences } from "@/lib/preferences";
import { isMoving } from "@/lib/processing";

/** Revenue is printed gross by some Reports and net by others. */
const REVENUE = ["RFOGRS", "RFONET"] as const;
const PROFIT = ["PATR"] as const;
const CONCEPTS = [...REVENUE, ...PROFIT];

const MARGINS = [
  { metric: "ebitda_margin", label: "EBITDA margin", formula: "EBITDA ÷ revenue" },
  { metric: "pat_margin", label: "PAT margin", formula: "PAT ÷ revenue" },
] as const;

const hasFacts = (history: History | undefined) =>
  Boolean(history?.rows.some((r) => r.cells.some((c) => c.fact)));

export function CompanyOverview({ companyId }: { companyId: string }) {
  const [prefs] = useNumberPreferences();
  const [chosenBasis, setChosenBasis] = useState<Basis | null>(null);
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);
  const { openUpload } = useFilingUploadDrawer();

  const reports = useQuery(companyReportsQuery(companyId));
  const reportList = reports.data?.reports ?? [];

  const consolidated = useQuery({
    queryKey: ["history", companyId, CONCEPTS, "consolidated"],
    queryFn: () => getFinancialHistory(companyId, CONCEPTS, "consolidated"),
  });
  // A Company that reports on one basis only: fall back to the one it has,
  // and say which is shown.
  const needStandalone = chosenBasis === "standalone" || (consolidated.isSuccess && !hasFacts(consolidated.data));
  const standalone = useQuery({
    queryKey: ["history", companyId, CONCEPTS, "standalone"],
    queryFn: () => getFinancialHistory(companyId, CONCEPTS, "standalone"),
    enabled: needStandalone,
  });
  const basis: Basis =
    chosenBasis ?? (consolidated.isSuccess && !hasFacts(consolidated.data) && hasFacts(standalone.data) ? "standalone" : "consolidated");
  const history = basis === "standalone" ? standalone : consolidated;
  const years = history.data?.fiscal_years ?? [];

  if (reports.data && reportList.length === 0) {
    return (
      <div className="flex flex-col gap-6 p-6 lg:p-8">
        <EmptyState
          title="No reports yet"
          description="Upload this company's annual reports to see its revenue, profit and margins here, each linked to the page it was read from."
          action={
            <Button variant="primary" onClick={() => openUpload()}>
              <Upload aria-hidden="true" className="size-4" />
              Upload report
            </Button>
          }
        />
      </div>
    );
  }

  const revenue = history.data ? firstReported(history.data, REVENUE) : null;
  const profit = history.data ? firstReported(history.data, PROFIT) : null;
  // Why a card is empty: still being read, or simply not in the Reports.
  const empty = reportList.some((r) => isMoving(r.processing))
    ? "Not extracted yet: a report is still being processed"
    : "Not reported in the reports read so far";

  return (
    <div className="flex flex-col gap-6 p-6 lg:p-8">
      <section aria-labelledby="key-figures" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="key-figures" className="text-base font-semibold text-fg">
            Key figures
          </h2>
          <Segmented label="Basis" value={basis} onChange={setChosenBasis} options={BASES} />
        </div>
        {history.isError ? (
          <ErrorState
            title="The key figures did not load"
            error={history.error}
            onRetry={() => void history.refetch()}
            retrying={history.isRefetching}
          />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 2xl:grid-cols-4">
            <MoneyCard
              label="Revenue from operations"
              series={revenue}
              loading={history.isPending}
              empty={empty}
              numbers={prefs}
              onOpen={setEvidence}
            />
            <MoneyCard
              label="Profit after tax"
              series={profit}
              loading={history.isPending}
              empty={empty}
              numbers={prefs}
              onOpen={setEvidence}
            />
            {MARGINS.map((m) => (
              <MarginCard
                key={m.metric}
                companyId={companyId}
                basis={basis}
                years={years}
                ready={history.isSuccess}
                {...m}
              />
            ))}
          </div>
        )}
      </section>

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-2">
        <LatestReports companyId={companyId} reports={reports} />
        <RecentResearch companyId={companyId} />
      </div>

      <EvidenceSheet target={evidence} companyId={companyId} onClose={() => setEvidence(null)} />
    </div>
  );
}

const SENTIMENT = { up: "positive", down: "negative", flat: "neutral" } as const;

/** An amount: the newest Fiscal year that has it, against the year before. */
function MoneyCard({
  label,
  series,
  loading,
  empty,
  numbers,
  onOpen,
}: {
  label: string;
  series: FigureSeries | null;
  loading: boolean;
  empty: string;
  numbers: NumberStyle;
  onOpen: (target: EvidenceTarget) => void;
}) {
  const latest = series ? latestPoint(series) : null;
  if (loading || !series || !latest?.fact) return <StatCard label={label} loading={loading} empty={empty} />;

  const shown = shownFigure(latest.fact, numbers);
  const prior = priorPoint(series, latest);
  const movement = prior ? moneyMovement(latest.rupees, prior.rupees) : null;
  const change: StatChange | null =
    movement && prior
      ? { ...movement, sentiment: SENTIMENT[movement.direction], against: `vs ${formatFiscalYear(prior.fiscalYear)}` }
      : null;
  const target = factTarget(latest.fact, `${label}, ${formatFiscalYear(latest.fiscalYear)}`);

  return (
    <StatCard
      label={label}
      value={shown.figure}
      unit={shown.unit}
      period={formatFiscalYear(latest.fiscalYear)}
      change={change}
      trend={{ label, points: series.points.map((p) => ({ label: formatFiscalYear(p.fiscalYear), value: p.rupees })) }}
      evidence={
        target.evidence_id || target.doc_id ? (
          <SourceButton page={target.page} label={`Show ${target.label} on its page`} onClick={() => onOpen(target)} />
        ) : null
      }
    />
  );
}

/** A margin, as the backend's Metric calculates it across the Fiscal years
 *  the history covers. */
function MarginCard({
  companyId,
  basis,
  years,
  ready,
  metric,
  label,
  formula,
}: {
  companyId: string;
  basis: Basis;
  years: string[];
  /** The history has answered, so `years` is final. */
  ready: boolean;
  metric: string;
  label: string;
  formula: string;
}) {
  const calculation = useQuery({
    queryKey: ["metric", metric, companyId, basis, years],
    queryFn: () => calculateMetric({ metric, company_id: companyId, fiscal_years: years, basis }),
    enabled: ready && years.length > 0,
    staleTime: 5 * 60_000,
  });
  const formulaNote = (
    <span className="text-xs text-fg-subtle" title={calculation.data?.results[0]?.formula}>
      {formula}
    </span>
  );

  if (!ready || (years.length > 0 && calculation.isPending)) return <StatCard label={label} loading />;
  if (calculation.isError) {
    return (
      <StatCard
        label={label}
        empty={
          <span className="flex flex-col items-start gap-2">
            <span role="alert">This could not be calculated: {(calculation.error as Error).message}</span>
            <Button size="sm" onClick={() => void calculation.refetch()} busy={calculation.isRefetching} busyLabel="Retrying">
              Try again
            </Button>
          </span>
        }
      />
    );
  }

  const points = metricSeries(calculation.data?.results ?? []);
  const latest = [...points].reverse().find((p) => p.value !== null);
  if (!latest) {
    const why = whyNot(points.at(-1)?.result);
    return <StatCard label={label} empty={`Not calculated (${formula}): ${why}`} />;
  }
  const prior = points.find(
    (p) => p.value !== null && fiscalYearStart(p.fiscalYear) === fiscalYearStart(latest.fiscalYear) - 1,
  );
  const movement = prior ? pointsMovement(latest.value, prior.value) : null;
  const change: StatChange | null =
    movement && prior
      ? { ...movement, sentiment: SENTIMENT[movement.direction], against: `vs ${formatFiscalYear(prior.fiscalYear)}` }
      : null;

  return (
    <StatCard
      label={label}
      value={latest.value!.toFixed(1)}
      unit="%"
      period={formatFiscalYear(latest.fiscalYear)}
      change={change}
      trend={{ label, points: points.map((p) => ({ label: formatFiscalYear(p.fiscalYear), value: p.value })) }}
      evidence={formulaNote}
    />
  );
}

const whyNot = (result: MetricResult | undefined) =>
  result?.reasons[0] ?? "it needs both figures for the same year and basis";

const CARD = "flex flex-col rounded-lg border border-line bg-surface-1";
const CARD_HEAD = "flex items-center justify-between gap-3 border-b border-line px-4 py-3";
const LINK = "focus-ring rounded-sm text-sm font-medium text-accent underline-offset-2 hover:underline";

function ListSkeleton() {
  return (
    <div aria-busy="true" className="flex flex-col gap-3 p-4">
      <span className="sr-only">Loading</span>
      {[0, 1, 2].map((i) => (
        <Skeleton key={i} height="1.125rem" width={i === 2 ? "60%" : "100%"} />
      ))}
    </div>
  );
}

function LatestReports({
  companyId,
  reports,
}: {
  companyId: string;
  reports: UseQueryResult<{ reports: CompanyReport[] }>;
}) {
  const reportChanged = useReportChanged(companyId);
  const state = useListState(reports);
  const newest = groupByFiscalYear(reports.data?.reports ?? [])
    .flatMap((g) => g.reports)
    .slice(0, 4);
  return (
    <section aria-labelledby="latest-reports" className={CARD}>
      <div className={CARD_HEAD}>
        <h2 id="latest-reports" className="text-base font-semibold text-fg">
          Latest reports
        </h2>
        <Link href={`/companies/${companyId}/reports`} className={LINK}>
          All reports
        </Link>
      </div>
      {state.loading ? (
        <ListSkeleton />
      ) : state.failed ? (
        <div className="p-4">
          <ErrorState
            compact
            title="The reports did not load"
            error={state.error}
            onRetry={state.retry}
            retrying={state.retrying}
          />
        </div>
      ) : (
        <ul>
          {state.outdated ? (
            <li className="border-b border-line px-4 py-2.5">
              <Outdated />
            </li>
          ) : null}
          {newest.map((r) => (
            <li key={r.doc_id} className="flex flex-col gap-1.5 border-b border-line px-4 py-2.5 last:border-b-0">
              <span className="flex items-center gap-3">
                <span className="tabular w-20 shrink-0 text-sm text-fg-muted">
                  {r.fiscal_year ? formatFiscalYear(r.fiscal_year) : "No year yet"}
                </span>
                <Link
                  href={`/companies/${companyId}/reports/${r.doc_id}`}
                  className="focus-ring min-w-0 flex-1 truncate rounded-sm text-sm font-medium text-fg underline-offset-2 hover:underline"
                >
                  {reportName(r)}
                </Link>
                {r.page_count ? <span className="tabular shrink-0 text-xs text-fg-subtle">{r.page_count} pages</span> : null}
                {needsConfirmation(r) ? <StatusPill tone="warning">Awaiting confirmation</StatusPill> : null}
              </span>
              <ReportProcessing
                compact
                docId={r.doc_id}
                name={reportName(r)}
                processing={r.processing}
                onChange={(next) => void reportChanged(r.doc_id, next)}
              />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function RecentResearch({ companyId }: { companyId: string }) {
  // The same query (and cache entry) as the Research tab.
  const pages = useInfiniteQuery({
    queryKey: ["conversations", "company", companyId],
    queryFn: ({ pageParam }) => listConversations({ companyId, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
  });
  const recent = (pages.data?.pages[0]?.conversations ?? []).slice(0, 4);
  const start = `/research?company=${encodeURIComponent(companyId)}`;
  return (
    <section aria-labelledby="recent-research" className={CARD}>
      <div className={CARD_HEAD}>
        <h2 id="recent-research" className="text-base font-semibold text-fg">
          Recent research
        </h2>
        {recent.length ? (
          <Link href={`/companies/${companyId}/research`} className={LINK}>
            All research
          </Link>
        ) : null}
      </div>
      {pages.isPending ? (
        <ListSkeleton />
      ) : pages.isError ? (
        <div className="p-4">
          <ErrorState
            compact
            title="The research did not load"
            error={pages.error}
            onRetry={() => void pages.refetch()}
            retrying={pages.isRefetching}
          />
        </div>
      ) : recent.length === 0 ? (
        <div className="flex flex-col items-start gap-3 p-4">
          <p className="text-sm text-fg-muted">
            No questions asked about this company yet. Answers cite the page each figure came from.
          </p>
          <Link href={start} className={buttonClass("secondary", "sm")}>
            New research
          </Link>
        </div>
      ) : (
        <ul>
          {recent.map((c) => (
            <li key={c.conversation_id} className="flex items-center gap-3 border-b border-line px-4 py-2.5 last:border-b-0">
              <Link
                href={`/research/${c.conversation_id}`}
                className="focus-ring min-w-0 flex-1 truncate rounded-sm text-sm font-medium text-fg underline-offset-2 hover:underline"
              >
                {c.title || "Untitled conversation"}
              </Link>
              <span className="shrink-0 text-xs text-fg-subtle" title={formatDateTime(c.updated_at)}>
                {formatRelative(c.updated_at)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
