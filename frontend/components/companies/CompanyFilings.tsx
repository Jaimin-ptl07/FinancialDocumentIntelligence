"use client";

/** A Company's Reports tab (ADR-0028, plan decision 6): its Reports grouped
 *  by Fiscal year, newest first, each with its type, statement bases, what
 *  happens to it (and its Retry), its page count, and its actions -- open it
 *  in the viewer, upload a new version, delete it. A Report that prints
 *  another Company's CIN, or a Fiscal year that already has a Report (#183),
 *  raises the awaiting-confirmation notice; it is never re-filed, and never
 *  replaces the other, on its own. `?confirm=<doc>` opens that Report's confirmation. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MoreHorizontal, TriangleAlert, Upload } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { ConfirmLink } from "@/components/companies/ConfirmLink";
import { companyReportsKey, companyReportsQuery, useListState, useReportChanged } from "@/components/companies/companyReports";
import { useFilingUploadDrawer } from "@/components/companies/FilingUploads";
import { Outdated, ReportProcessing } from "@/components/processing/ReportProcessing";
import { Button, IconButton, buttonClass } from "@/components/ui/Button";
import { cn } from "@/components/ui/cn";
import { Dialog } from "@/components/ui/Dialog";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/Feedback";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/Menu";
import { Skeleton } from "@/components/ui/Skeleton";
import { StatusPill } from "@/components/ui/StatusPill";
import type { CompanyReport, Processing } from "@/lib/api/schema";
import { deleteCompanyReport } from "@/lib/api/v1client";
import { groupByFiscalYear, needsConfirmation, reportTypeLabel } from "@/lib/filings";
import { formatDateTime, formatFiscalYear, formatRelative } from "@/lib/format";

const COLUMNS = 7;
/** On a phone a row is a small card: name and actions, and the status below. */
const WIDE = "max-md:hidden";
const TH = "whitespace-nowrap px-3 py-2 text-left text-xs font-medium text-fg-muted";
const TD = "px-3 py-2.5 align-top text-sm text-fg";

export const reportName = (r: CompanyReport) => r.filename ?? r.doc_key ?? r.doc_id;

const basisLabel = (basis: string) => basis.charAt(0).toUpperCase() + basis.slice(1);

/** What the columns left out on a phone say, in one line. */
const phoneDetails = (r: CompanyReport) =>
  [
    reportTypeLabel(r.report_type),
    r.bases_present.map(basisLabel).join(", "),
    r.page_count ? `${r.page_count} pages` : "",
    formatRelative(r.uploaded_at),
  ]
    .filter(Boolean)
    .join(" · ");

export function CompanyFilings({ companyId }: { companyId: string }) {
  const confirmParam = useSearchParams().get("confirm");
  const router = useRouter();
  const pathname = usePathname();
  const [confirming, setConfirming] = useState<string | null>(confirmParam);
  const [deleting, setDeleting] = useState<CompanyReport | null>(null);
  const { openUpload } = useFilingUploadDrawer();

  const reports = useQuery(companyReportsQuery(companyId));
  const reportChanged = useReportChanged(companyId);
  const state = useListState(reports);
  const list = reports.data?.reports ?? [];
  const groups = groupByFiscalYear(list);
  const awaiting = list.filter(needsConfirmation);

  const toggleConfirm = (docId: string) => {
    const closing = confirming === docId;
    setConfirming(closing ? null : docId);
    // A link that asked for this confirmation has done its job once it closes.
    if (closing && confirmParam) router.replace(pathname);
  };

  return (
    <div className="flex flex-col gap-6 p-6 lg:p-8">
      <div>
        <h2 className="text-base font-semibold text-fg">Reports</h2>
        <p className="mt-1 text-sm text-fg-muted">
          Annual reports filed under this company, by fiscal year. Open one to read it beside the figures taken from it.
        </p>
      </div>

      {awaiting.length > 0 ? (
        <section
          aria-label="Awaiting confirmation"
          className="flex gap-3 rounded-md border border-warning-line bg-warning-subtle p-4 text-sm text-fg"
        >
          <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warning" />
          <div className="min-w-0 flex-1">
            <p className="font-medium">
              {awaiting.length === 1 ? "One report is" : `${awaiting.length} reports are`} awaiting your confirmation
            </p>
            <p className="mt-0.5 text-fg-muted">
              These could not be filed here with certainty, or another report already covers their fiscal year.
              Nothing is moved until you confirm or correct each one, and no report is replaced.
            </p>
            <ul className="mt-3 flex flex-col gap-2">
              {awaiting.map((r) => (
                <li key={r.doc_id} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="font-medium">{reportName(r)}</span>
                  <span className="text-fg-muted">{r.link_reason ?? "Needs a check"}</span>
                  <Button size="sm" onClick={() => setConfirming(r.doc_id)}>
                    Review
                  </Button>
                </li>
              ))}
            </ul>
          </div>
        </section>
      ) : null}

      {state.outdated ? <Outdated /> : null}
      {state.failed ? (
        <ErrorState
          title="The reports did not load"
          error={state.error}
          onRetry={state.retry}
          retrying={state.retrying}
        />
      ) : null}
      {state.loading ? <ReportsSkeleton /> : null}
      {reports.data && list.length === 0 ? (
        <EmptyState
          title="No reports yet"
          description="Upload this company's annual reports, several years at once if you have them. Each is read and filed under its fiscal year."
          action={
            <Button variant="primary" onClick={() => openUpload()}>
              <Upload aria-hidden="true" className="size-4" />
              Upload report
            </Button>
          }
        />
      ) : null}

      {groups.map((g) => {
        const year = g.fiscalYear ? formatFiscalYear(g.fiscalYear) : "Fiscal year not known yet";
        return (
          <section key={g.fiscalYear ?? "undated"} aria-label={year} className="flex flex-col gap-2">
            <h3 className="tabular text-sm font-semibold text-fg">{year}</h3>
            <div className="overflow-x-auto rounded-lg border border-line bg-surface-1">
              {/* Fixed column widths, so the years line up under one another. */}
              <table className="w-full table-fixed max-md:block md:min-w-280 border-collapse">
                <caption className="sr-only">{`Reports for ${g.fiscalYear ? year : "an unknown fiscal year"}`}</caption>
                <colgroup className={WIDE}>
                  <col />
                  <col className="w-28" />
                  <col className="w-36" />
                  <col className="w-88" />
                  <col className="w-16" />
                  <col className="w-32" />
                  <col className="w-28" />
                </colgroup>
                <thead className={WIDE}>
                  <tr className="border-b border-line">
                    <th scope="col" className={TH}>Report</th>
                    <th scope="col" className={TH}>Type</th>
                    <th scope="col" className={TH}>Basis</th>
                    <th scope="col" className={TH}>Status</th>
                    <th scope="col" className={cn(TH, "text-right")}>Pages</th>
                    <th scope="col" className={TH}>Uploaded</th>
                    <th scope="col" className={cn(TH, "text-right")}>
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody className="max-md:block">
                  {g.reports.map((r) => (
                    <ReportRow
                      key={r.doc_id}
                      companyId={companyId}
                      report={r}
                      confirming={confirming === r.doc_id}
                      onConfirm={() => toggleConfirm(r.doc_id)}
                      onStatus={(next) => void reportChanged(r.doc_id, next)}
                      onReupload={() => openUpload(r)}
                      onDelete={() => setDeleting(r)}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        );
      })}

      {deleting ? <DeleteFiling companyId={companyId} report={deleting} onClose={() => setDeleting(null)} /> : null}
    </div>
  );
}

function ReportsSkeleton() {
  return (
    <div aria-busy="true" className="flex flex-col gap-2">
      <span className="sr-only">Loading reports</span>
      <Skeleton width="6rem" height="1.125rem" />
      <div className="flex flex-col gap-3 rounded-lg border border-line bg-surface-1 p-4">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} height="1.25rem" width={i === 2 ? "70%" : "100%"} />
        ))}
      </div>
    </div>
  );
}

function ReportRow({
  companyId,
  report: r,
  confirming,
  onConfirm,
  onStatus,
  onReupload,
  onDelete,
}: {
  companyId: string;
  report: CompanyReport;
  confirming: boolean;
  onConfirm: () => void;
  /** A Retry brought a newer status; null: the Report is gone. */
  onStatus: (processing: Processing | null) => void;
  onReupload: () => void;
  onDelete: () => void;
}) {
  const href = `/companies/${companyId}/reports/${r.doc_id}`;
  const name = reportName(r);
  return (
    <>
      <tr className="border-b border-line last:border-b-0 hover:bg-surface-2 max-md:grid max-md:grid-cols-[minmax(0,1fr)_auto]">
        <td className={cn(TD, "wrap-anywhere")}>
          <Link href={href} className="focus-ring rounded-sm font-medium text-fg underline-offset-2 hover:underline">
            {name}
          </Link>
          {r.version && r.version > 1 ? (
            <span className="tabular ml-2 text-xs text-fg-subtle">v{r.version}</span>
          ) : null}
          <p className="mt-0.5 text-xs text-fg-muted md:hidden">{phoneDetails(r)}</p>
        </td>
        <td className={cn(TD, WIDE, "whitespace-nowrap text-fg-muted")}>{reportTypeLabel(r.report_type)}</td>
        <td className={cn(TD, WIDE, "text-fg-muted")}>
          {r.bases_present.length ? r.bases_present.map(basisLabel).join(", ") : <span className="text-fg-subtle">Not known yet</span>}
        </td>
        <td className={cn(TD, "max-md:order-last max-md:col-span-2 max-md:pt-0")}>
          {needsConfirmation(r) ? (
            <span className="mb-2 flex flex-wrap items-center gap-2">
              <StatusPill tone="warning">Awaiting confirmation</StatusPill>
              <Button size="sm" aria-expanded={confirming} onClick={onConfirm}>
                Review
              </Button>
            </span>
          ) : null}
          <ReportProcessing docId={r.doc_id} name={name} processing={r.processing} onChange={onStatus} />
        </td>
        <td className={cn(TD, WIDE, "tabular text-right")}>
          {r.page_count ?? <span className="text-fg-subtle">—</span>}
        </td>
        <td className={cn(TD, WIDE, "whitespace-nowrap text-fg-muted")}>
          <span title={formatDateTime(r.uploaded_at)}>{formatRelative(r.uploaded_at)}</span>
        </td>
        <td className={cn(TD, "text-right")}>
          <span className="flex items-center justify-end gap-1">
            <span className={WIDE}>
              <Link href={href} className={buttonClass("secondary", "sm")} aria-label={`Open ${name} in the viewer`}>
                Open
              </Link>
            </span>
            <Menu>
              <MenuTrigger asChild>
                <IconButton size="sm" label={`Actions for ${name}`}>
                  <MoreHorizontal aria-hidden="true" className="size-4" />
                </IconButton>
              </MenuTrigger>
              <MenuContent align="end">
                <MenuItem onSelect={onReupload}>Upload a new version</MenuItem>
                <MenuItem tone="danger" onSelect={onDelete}>
                  Delete
                </MenuItem>
              </MenuContent>
            </Menu>
          </span>
        </td>
      </tr>
      {confirming ? (
        <tr className="border-b border-line last:border-b-0 max-md:block">
          <td colSpan={COLUMNS} className="max-md:block bg-surface-2 px-3 py-3">
            <ConfirmLink report={r} companyId={companyId} onDone={onConfirm} />
          </td>
        </tr>
      ) : null}
    </>
  );
}

function DeleteFiling({ companyId, report, onClose }: { companyId: string; report: CompanyReport; onClose: () => void }) {
  const queryClient = useQueryClient();
  const remove = useMutation({
    mutationFn: () => deleteCompanyReport(companyId, report.doc_id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: companyReportsKey(companyId) });
      void queryClient.invalidateQueries({ queryKey: ["companies"] });
      onClose();
    },
  });
  const name = report.filename ?? report.doc_id;
  return (
    <Dialog
      open
      onClose={onClose}
      title="Delete this report?"
      description={`${name}${report.version ? ` (version ${report.version})` : ""} and everything read from it (its pages, tables and figures) are removed. This cannot be undone.`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger" busy={remove.isPending} busyLabel="Deleting" onClick={() => remove.mutate()}>
            Delete report
          </Button>
        </>
      }
    >
      {remove.isError ? <ErrorState compact title="The report was not deleted" error={remove.error} /> : null}
    </Dialog>
  );
}
