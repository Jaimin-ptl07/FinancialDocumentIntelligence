"use client";

/** Add filing (UX2, #83): annual reports dropped into a Company, several
 *  years at once. Each file gets its own Fiscal year (pre-filled from its
 *  name when it says one) and report type, is uploaded into the Company and
 *  starts reading; its processing is then followed live, file by file.
 *
 *  The drawer is not modal, and the uploads live in the Company page
 *  (`useFilingUploads`), not in the drawer: closing it, or working beside
 *  it, never loses track of a file still being read. Replaces the interim
 *  "Add a filing" dialog #82 put on Companies. */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";

import { companyReportsKey, companyReportsQuery, useListState, useReportChanged } from "@/components/companies/companyReports";
import { Outdated, ReportProcessing } from "@/components/processing/ReportProcessing";
import { Button } from "@/components/ui/Button";
import { Drawer } from "@/components/ui/Drawer";
import { ErrorState } from "@/components/ui/Feedback";
import { FileDrop } from "@/components/ui/FileDrop";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import { Skeleton } from "@/components/ui/Skeleton";
import { StatusPill } from "@/components/ui/StatusPill";
import type { CompanyReport, ExistingReport } from "@/lib/api/schema";
import { uploadCompanyReport } from "@/lib/api/v1client";
import {
  REPORT_TYPES,
  existingReportName,
  existingReportOf,
  fiscalYearLabel,
  guessFiscalYear,
} from "@/lib/filings";
import { formatBytes, formatDateTime } from "@/lib/format";

export interface UploadItem {
  key: string;
  filename: string;
  fiscalYear: string | null;
  status: "uploading" | "uploaded" | "failed";
  error?: string;
  docId?: string;
  /** False: the same bytes were already this Company's Report. */
  created?: boolean;
  /** Refused because its Fiscal year already has this Report: nothing is
   *  replaced until the Invitee says so (#183). `pending` is what to send again. */
  existing?: { report: ExistingReport; pending: PendingFile };
}

export interface PendingFile {
  key: string;
  file: File;
  fiscalYear: string;
  reportType: string;
}

let sequence = 0;
const nextKey = () => `f${++sequence}`;

/** The uploads started from a Company page, kept for as long as the page is
 *  open. Each finished upload refreshes the Company's filings, so the new
 *  Report appears in its Fiscal year without a reload. */
export function useFilingUploads(companyId: string) {
  const queryClient = useQueryClient();
  const [items, setItems] = useState<UploadItem[]>([]);
  const patch = useCallback(
    (key: string, change: Partial<UploadItem>) =>
      setItems((all) => all.map((i) => (i.key === key ? { ...i, ...change } : i))),
    [],
  );

  const start = useCallback(
    (files: PendingFile[], replaces?: string) => {
      setItems((all) => [
        ...files.map((f) => ({
          key: f.key,
          filename: f.file.name,
          fiscalYear: fiscalYearLabel(f.fiscalYear),
          status: "uploading" as const,
        })),
        // A file sent again takes the place of its refused attempt.
        ...all.filter((i) => !files.some((f) => f.key === i.key)),
      ]);
      return Promise.all(
        files.map(async (f) => {
          try {
            const done = await uploadCompanyReport(companyId, f.file, {
              fiscalYear: fiscalYearLabel(f.fiscalYear),
              reportType: f.reportType,
              replaces,
            });
            // In the list before the row asks for it, so it needs no request of its own.
            queryClient.setQueryData<{ reports: CompanyReport[] }>(
              companyReportsKey(companyId),
              (list) =>
                list && { reports: [done.report, ...list.reports.filter((r) => r.doc_id !== done.report.doc_id)] },
            );
            patch(f.key, { status: "uploaded", docId: done.report.doc_id, created: done.created });
          } catch (error) {
            const report = existingReportOf(error);
            patch(f.key, {
              status: "failed",
              error: (error as Error).message,
              existing: report ? { report, pending: f } : undefined,
            });
          } finally {
            void queryClient.invalidateQueries({ queryKey: companyReportsKey(companyId) });
            void queryClient.invalidateQueries({ queryKey: ["companies"] });
          }
        }),
      );
    },
    [companyId, patch, queryClient],
  );

  const clearFinished = useCallback(
    () => setItems((all) => all.filter((i) => i.status === "uploading")),
    [],
  );
  return { companyId, items, start, clearFinished };
}

export function AddFilingDrawer({
  open,
  onClose,
  uploads,
  replaces,
}: {
  open: boolean;
  onClose: () => void;
  uploads: ReturnType<typeof useFilingUploads>;
  /** Re-upload as a new version of this Report: one file, its year and type. */
  replaces?: CompanyReport | null;
}) {
  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={replaces ? "Upload a new version" : "Add filing"}
      description={
        replaces
          ? `A corrected copy of ${replaces.filename ?? "this Report"} becomes its next version.`
          : "Annual report PDFs, one or several years at once. Each is filed under this Company and read step by step; you can keep working while they run."
      }
    >
      {/* Keyed so a different Report (or none) starts a fresh form. */}
      <AddFilingForm key={replaces?.doc_id ?? "new"} uploads={uploads} replaces={replaces ?? null} onDone={replaces ? onClose : undefined} />
      <UploadList uploads={uploads} />
    </Drawer>
  );
}

function AddFilingForm({
  uploads,
  replaces,
  onDone,
}: {
  uploads: ReturnType<typeof useFilingUploads>;
  replaces: CompanyReport | null;
  onDone?: () => void;
}) {
  const [pending, setPending] = useState<PendingFile[]>([]);
  const [tried, setTried] = useState(false);

  const add = (files: File[]) =>
    setPending((now) => [
      ...(replaces ? [] : now),
      ...files.map((file) => ({
        key: nextKey(),
        file,
        fiscalYear: replaces?.fiscal_year ?? guessFiscalYear(file.name) ?? "",
        reportType: replaces?.report_type ?? REPORT_TYPES[0].value,
      })),
    ]);
  const change = (key: string, next: Partial<PendingFile>) =>
    setPending((now) => now.map((p) => (p.key === key ? { ...p, ...next } : p)));
  const invalid = (p: PendingFile) => p.fiscalYear.trim() !== "" && fiscalYearLabel(p.fiscalYear) === null;

  const submit = () => {
    setTried(true);
    if (pending.length === 0 || pending.some(invalid)) return;
    void uploads.start(pending, replaces?.doc_id);
    setPending([]);
    setTried(false);
    onDone?.();
  };

  return (
    <form
      aria-label={replaces ? "Upload a new version" : "Add filing"}
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      className="flex flex-col gap-4"
    >
      <FileDrop
        label="Annual report PDFs"
        accept="application/pdf,.pdf"
        multiple={!replaces}
        files={[]}
        onFiles={add}
        hint={replaces ? "One PDF: the corrected copy" : "PDF only; drop several years together"}
      />
      {pending.length > 0 ? (
        <ul aria-label="Files to upload" className="flex flex-col gap-3">
          {pending.map((p) => (
            <li key={p.key} className="rounded-md border border-line bg-surface-1 p-3">
              <div className="flex items-baseline justify-between gap-3">
                <span className="min-w-0 break-words text-sm font-medium text-fg">{p.file.name}</span>
                <span className="tabular shrink-0 text-xs text-fg-muted">{formatBytes(p.file.size)}</span>
              </div>
              <div className="mt-2 flex flex-wrap items-end gap-3">
                <div className="min-w-36 flex-1">
                  <Input
                    label={`Fiscal year of ${p.file.name}`}
                    className="tabular"
                    value={p.fiscalYear}
                    placeholder="FY2024-25"
                    onChange={(e) => change(p.key, { fiscalYear: e.target.value })}
                    hint={p.fiscalYear ? undefined : "Read from the Report when left empty"}
                    error={tried && invalid(p) ? "Write it as FY2024-25" : undefined}
                  />
                </div>
                <div className="min-w-36 flex-1">
                  <Select
                    label={`Report type of ${p.file.name}`}
                    value={p.reportType}
                    onChange={(e) => change(p.key, { reportType: e.target.value })}
                    options={REPORT_TYPES.map((t) => ({ value: t.value, label: t.label }))}
                  />
                </div>
                {replaces ? null : (
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`Remove ${p.file.name}`}
                    onClick={() => setPending((now) => now.filter((q) => q.key !== p.key))}
                  >
                    Remove
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>
      ) : null}
      <div>
        <Button variant="primary" type="submit" disabled={pending.length === 0}>
          {replaces
            ? "Upload new version"
            : pending.length > 1
              ? `Upload ${pending.length} filings`
              : "Upload filing"}
        </Button>
      </div>
    </form>
  );
}

function UploadList({ uploads }: { uploads: ReturnType<typeof useFilingUploads> }) {
  const reports = useQuery({
    ...companyReportsQuery(uploads.companyId),
    enabled: uploads.items.some((i) => i.status === "uploaded"),
  });
  const state = useListState(reports);
  const reportChanged = useReportChanged(uploads.companyId);
  if (uploads.items.length === 0) return null;
  // One request follows them all. A Report that has left the Company (it was
  // filed under another one) asks for itself.
  const statusOf = (docId: string) => reports.data?.reports.find((r) => r.doc_id === docId)?.processing;
  return (
    <section aria-label="Uploads" className="mt-6 flex flex-col gap-2">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-sm font-semibold text-fg">Uploads</h3>
        {uploads.items.some((i) => i.status !== "uploading") ? (
          <Button variant="ghost" size="sm" onClick={uploads.clearFinished}>
            Clear finished
          </Button>
        ) : null}
      </div>
      {state.failed ? (
        <ErrorState compact title="The status did not load" onRetry={state.retry} retrying={state.retrying} />
      ) : null}
      {state.outdated ? <Outdated /> : null}
      <ul className="flex flex-col gap-2">
        {uploads.items.map((item) => (
          <li key={item.key} aria-label={item.filename} className="rounded-md border border-line bg-surface-1 p-3">
            <div className="flex items-baseline justify-between gap-3">
              <span className="min-w-0 break-words text-sm font-medium text-fg">{item.filename}</span>
              <span className="tabular shrink-0 text-xs text-fg-muted">{item.fiscalYear ?? "Year from the report"}</span>
            </div>
            <div className="mt-2">
              {item.status === "uploading" ? <StatusPill tone="running">Uploading</StatusPill> : null}
              {item.status === "failed" && item.existing ? (
                <div role="alert" className="flex flex-col items-start gap-2 text-xs text-fg">
                  <StatusPill tone="warning">Not uploaded yet</StatusPill>
                  <p>
                    {item.existing.report.fiscal_year} already has a report here:{" "}
                    <span className="font-medium">{existingReportName(item.existing.report)}</span>
                    {item.existing.report.uploaded_at
                      ? `, uploaded ${formatDateTime(item.existing.report.uploaded_at)}`
                      : ""}
                    . If you replace it, this file becomes its new version and its figures are used from then on.
                    Otherwise leave it, or upload this file under another fiscal year.
                  </p>
                  <Button
                    size="sm"
                    aria-label={`Replace ${existingReportName(item.existing.report)} with ${item.filename}`}
                    onClick={() => void uploads.start([item.existing!.pending], item.existing!.report.doc_id)}
                  >
                    Replace the existing report
                  </Button>
                </div>
              ) : item.status === "failed" ? (
                <p role="alert" className="flex flex-wrap items-center gap-2 text-xs text-fg">
                  <StatusPill tone="negative">Not uploaded</StatusPill> {item.error}
                </p>
              ) : null}
              {item.status === "uploaded" && item.docId ? (
                item.created === false ? (
                  <StatusPill tone="neutral">Already filed here: the same file</StatusPill>
                ) : state.failed ? (
                  <StatusPill tone="neutral">Uploaded</StatusPill>
                ) : state.loading ? (
                  <Skeleton width="8rem" height="1.25rem" />
                ) : (
                  <ReportProcessing
                    docId={item.docId}
                    name={item.filename}
                    processing={statusOf(item.docId)}
                    onChange={(next) => void reportChanged(item.docId!, next)}
                  />
                )
              ) : null}
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

