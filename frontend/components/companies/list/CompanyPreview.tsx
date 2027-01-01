"use client";

/** A Company at a glance, in a side sheet beside the list: its identifiers,
 *  the filings it has and how far each has been read, its latest headline
 *  figures, and the way into the Company itself. The list stays usable
 *  beside it; Escape closes it. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { type ReactNode, useRef } from "react";

import { useListState, useReportChanged } from "@/components/companies/companyReports";
import { Outdated, ReportProcessing } from "@/components/processing/ReportProcessing";
import { Button, buttonClass } from "@/components/ui/Button";
import { Identifier } from "@/components/ui/CopyButton";
import { ErrorState } from "@/components/ui/Feedback";
import { Menu, MenuContent, MenuTrigger } from "@/components/ui/Menu";
import { Sheet } from "@/components/ui/Sheet";
import { Skeleton, SkeletonText } from "@/components/ui/Skeleton";
import { ExtractionPill, StatusPill } from "@/components/ui/StatusPill";
import type { Basis, CompanyReport, CompanySummary } from "@/lib/api/schema";
import { getCompany, getFinancialHistory } from "@/lib/api/v1client";
import { groupByFiscalYear, needsConfirmation } from "@/lib/filings";
import { formatDateTime, formatFiscalYear, formatRelative } from "@/lib/format";
import { useNumberPreferences } from "@/lib/preferences";
import { aliasesOf, extractionOf, identifiersQuery, listingsOf, plainError, reportsQuery } from "./data";
import { HEADLINE_CONCEPTS, headlineFigures, headlineText } from "./figures";
import { MembershipMenuItems, useMemberships } from "./workspaces";

const FILINGS_SHOWN = 8;

function Section({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-sm font-semibold text-fg">{title}</h3>
        {aside ? <span className="text-xs text-fg-muted">{aside}</span> : null}
      </div>
      {children}
    </section>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-h-7 items-center gap-3">
      <dt className="w-28 shrink-0 text-fg-muted">{label}</dt>
      <dd className="min-w-0 flex-1 text-fg">{children}</dd>
    </div>
  );
}

export function CompanyPreview({
  companyId,
  summary,
  listReady,
  onClose,
  onUpload,
}: {
  companyId: string;
  /** The Company's row, when the list holds it. */
  summary: CompanySummary | null;
  /** False while the list is still loading: the row may yet turn up. */
  listReady: boolean;
  onClose: () => void;
  onUpload: () => void;
}) {
  const open = useRef<HTMLAnchorElement>(null);
  // A preview opened from a link may be of a Company the list is not showing.
  const fetched = useQuery({ queryKey: ["company", companyId], queryFn: () => getCompany(companyId), enabled: !summary && listReady });
  const company = summary ?? fetched.data ?? null;

  return (
    <Sheet
      open
      onClose={onClose}
      title={company?.name ?? (fetched.isError ? "Company" : <Skeleton width="14rem" />)}
      description={company?.sector ?? undefined}
      initialFocus={open}
      footer={
        <>
          <Link href={`/research?company=${encodeURIComponent(companyId)}`} className={buttonClass("secondary")}>
            Research
          </Link>
          <Button onClick={onUpload}>Upload filing</Button>
          <Link ref={open} href={`/companies/${companyId}`} className={buttonClass("primary")}>
            Open company
          </Link>
        </>
      }
    >
      {fetched.isError ? (
        <ErrorState title="This company did not load" error={plainError(fetched.error)} onRetry={() => void fetched.refetch()} />
      ) : (
        <div className="flex flex-col gap-6 text-sm">
          <KeyFacts companyId={companyId} cin={company?.cin ?? null} summary={summary} />
          <LatestFigures companyId={companyId} />
          <Filings companyId={companyId} />
        </div>
      )}
    </Sheet>
  );
}

// ---------------------------------------------------------------- key facts

function KeyFacts({ companyId, cin, summary }: { companyId: string; cin: string | null; summary: CompanySummary | null }) {
  const identifiers = useQuery(identifiersQuery(companyId));
  const reports = useQuery(reportsQuery(companyId));
  const { memberships } = useMemberships(companyId);
  const listings = listingsOf(identifiers.data?.identifiers ?? []);
  const aliases = aliasesOf(identifiers.data?.identifiers ?? []);
  const extraction = reports.data ? extractionOf(reports.data.reports) : null;
  const inWorkspaces = memberships.filter((m) => m.member).map((m) => m.name);

  return (
    <Section title="Key facts">
      <dl className="flex flex-col">
        <Fact label="CIN">{cin ? <Identifier value={cin} label="CIN" /> : <Skeleton width="11rem" />}</Fact>
        {identifiers.isPending ? (
          <Fact label="Listed as">
            <Skeleton width="8rem" />
          </Fact>
        ) : (
          listings.map((l) => (
            <Fact key={`${l.label}-${l.value}`} label={l.label}>
              <Identifier value={l.value} label={l.label} />
            </Fact>
          ))
        )}
        {aliases.length > 0 ? <Fact label="Also known as">{aliases.join(", ")}</Fact> : null}
        {summary ? (
          <>
            <Fact label="Filings">
              <span className="tabular">{summary.report_count}</span>
            </Fact>
            {summary.latest_fiscal_year ? (
              <Fact label="Latest FY">
                <span className="tabular">{formatFiscalYear(summary.latest_fiscal_year)}</span>
              </Fact>
            ) : null}
          </>
        ) : null}
        <Fact label="Extraction">
          {extraction ? (
            <span className="flex flex-wrap items-center gap-2">
              <ExtractionPill state={extraction.state} />
              {extraction.total > 0 ? <span className="text-xs text-fg-muted">{extraction.detail}</span> : null}
            </span>
          ) : reports.isError ? (
            <span className="text-fg-muted">Not known</span>
          ) : (
            <Skeleton width="5.5rem" height="1.25rem" />
          )}
        </Fact>
        {summary?.last_activity_at ? (
          <Fact label="Last activity">
            <time dateTime={summary.last_activity_at} title={formatDateTime(summary.last_activity_at)}>
              {formatRelative(summary.last_activity_at)}
            </time>
          </Fact>
        ) : null}
        {memberships.length > 0 ? (
          <Fact label="Workspaces">
            <span className="flex items-center justify-between gap-2">
              <span className={inWorkspaces.length ? "min-w-0 truncate" : "text-fg-muted"}>
                {inWorkspaces.length ? inWorkspaces.join(", ") : "None"}
              </span>
              <Menu>
                <MenuTrigger asChild>
                  <Button size="sm" variant="ghost">
                    Change
                  </Button>
                </MenuTrigger>
                <MenuContent align="end">
                  <MembershipMenuItems companyId={companyId} companyName={summary?.name ?? "this company"} />
                </MenuContent>
              </Menu>
            </span>
          </Fact>
        ) : null}
      </dl>
    </Section>
  );
}

// ----------------------------------------------------------- latest figures

function LatestFigures({ companyId }: { companyId: string }) {
  const [prefs] = useNumberPreferences();
  const history = (basis: Basis, enabled: boolean) => ({
    queryKey: ["history", companyId, HEADLINE_CONCEPTS, basis],
    queryFn: () => getFinancialHistory(companyId, HEADLINE_CONCEPTS, basis),
    staleTime: 5 * 60_000,
    enabled,
  });
  const consolidated = useQuery(history("consolidated", true));
  const fromConsolidated = headlineFigures(consolidated.data);
  // A Company that reports on one basis only has no consolidated figures.
  const standalone = useQuery(history("standalone", consolidated.isSuccess && fromConsolidated.length === 0));
  const figures = fromConsolidated.length > 0 ? fromConsolidated : headlineFigures(standalone.data);
  const basis = fromConsolidated.length > 0 ? "Consolidated" : "Standalone";
  const loading = consolidated.isPending || (fromConsolidated.length === 0 && standalone.isLoading);

  if (loading) {
    return (
      <Section title="Latest figures">
        <SkeletonText lines={3} />
      </Section>
    );
  }
  // No facts (or none could be read): the block is left out, not filled in.
  if (figures.length === 0) return null;
  return (
    <Section title="Latest figures" aside={basis}>
      <dl className="flex flex-col rounded-md border border-line">
        {figures.map((f) => (
          <div key={f.concept} className="flex items-baseline justify-between gap-3 border-b border-line px-3 py-2 last:border-b-0">
            <dt className="min-w-0 text-fg-muted">
              {f.label} <span className="tabular whitespace-nowrap text-xs text-fg-subtle">{f.fiscalYear}</span>
            </dt>
            <dd className="tabular shrink-0 whitespace-nowrap font-medium text-fg">{headlineText(f.fact, prefs)}</dd>
          </div>
        ))}
      </dl>
      <Link href={`/companies/${companyId}/financials`} className="focus-ring self-start rounded-sm text-accent hover:text-accent-hover hover:underline">
        View financials
      </Link>
    </Section>
  );
}

// ------------------------------------------------------------------ filings

function FilingRow({ companyId, report }: { companyId: string; report: CompanyReport }) {
  const reportChanged = useReportChanged(companyId);
  const name = report.filename ?? report.doc_key ?? report.doc_id;
  return (
    <li className="flex flex-col gap-1.5 border-b border-line px-3 py-2 last:border-b-0">
      <span className="flex items-center gap-3">
        <span className="tabular w-20 shrink-0 text-fg-muted">{report.fiscal_year ? formatFiscalYear(report.fiscal_year) : "No year"}</span>
        <Link
          href={`/companies/${companyId}/reports/${report.doc_id}`}
          title={name}
          className="focus-ring min-w-0 flex-1 truncate rounded-sm text-fg hover:text-accent"
        >
          {name}
        </Link>
        {needsConfirmation(report) ? (
          <Link href={`/companies/${companyId}?confirm=${report.doc_id}`} className="focus-ring shrink-0 rounded-full">
            <StatusPill tone="warning">Confirm</StatusPill>
          </Link>
        ) : null}
      </span>
      <ReportProcessing
        compact
        docId={report.doc_id}
        name={name}
        processing={report.processing}
        onChange={(next) => void reportChanged(report.doc_id, next)}
      />
    </li>
  );
}

function Filings({ companyId }: { companyId: string }) {
  const reports = useQuery(reportsQuery(companyId));
  const state = useListState(reports);
  if (state.loading) {
    return (
      <Section title="Filings">
        <SkeletonText lines={3} />
      </Section>
    );
  }
  if (!reports.data) {
    return (
      <Section title="Filings">
        <ErrorState compact title="The filings did not load" onRetry={state.retry} retrying={state.retrying} />
      </Section>
    );
  }
  const all = groupByFiscalYear(reports.data.reports).flatMap((g) => g.reports);
  if (all.length === 0) {
    return (
      <Section title="Filings">
        <p className="rounded-md border border-line px-3 py-3 text-fg-muted">
          No filings yet. Upload an annual report to start reading it.
        </p>
      </Section>
    );
  }
  return (
    <Section title="Filings" aside={<span className="tabular">{all.length}</span>}>
      {state.outdated ? <Outdated /> : null}
      <ul className="flex flex-col rounded-md border border-line">
        {all.slice(0, FILINGS_SHOWN).map((r) => (
          <FilingRow key={r.doc_id} companyId={companyId} report={r} />
        ))}
      </ul>
      {all.length > FILINGS_SHOWN ? (
        <p className="text-xs text-fg-muted">
          Showing the latest {FILINGS_SHOWN} of {all.length}. Open the company for the rest.
        </p>
      ) : null}
    </Section>
  );
}
