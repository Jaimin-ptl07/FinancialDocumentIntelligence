"use client";

/** What uploading into a Company (AddFilingDrawer) and into a Batch
 *  (components/processing/AddReports) have in common: a chosen PDF with its
 *  Fiscal year and type, and the question before it replaces a Report. */

import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import { StatusPill } from "@/components/ui/StatusPill";
import type { CompanyReport, ExistingReport } from "@/lib/api/schema";
import { REPORT_TYPES, existingReportName, fiscalYearLabel, guessFiscalYear } from "@/lib/filings";
import { formatBytes, formatDateTime } from "@/lib/format";

export interface PendingFile {
  key: string;
  file: File;
  fiscalYear: string;
  reportType: string;
}

let sequence = 0;

/** With what its name says, or the year and type of the Report it replaces. */
export const pendingFile = (file: File, replaces?: CompanyReport | null): PendingFile => ({
  key: `f${++sequence}`,
  file,
  fiscalYear: replaces?.fiscal_year ?? guessFiscalYear(file.name) ?? "",
  reportType: replaces?.report_type ?? REPORT_TYPES[0].value,
});

export const hasBadYear = (p: PendingFile) => p.fiscalYear.trim() !== "" && fiscalYearLabel(p.fiscalYear) === null;

export function PendingFileRow({
  pending: p,
  tried,
  onChange,
  onRemove,
}: {
  pending: PendingFile;
  /** An upload was asked for: say what is wrong. */
  tried: boolean;
  onChange: (next: Partial<PendingFile>) => void;
  onRemove?: () => void;
}) {
  return (
    <li className="rounded-md border border-line bg-surface-1 p-3">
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
            onChange={(e) => onChange({ fiscalYear: e.target.value })}
            hint={p.fiscalYear ? undefined : "Read from the Report when left empty"}
            error={tried && hasBadYear(p) ? "Write it as FY2024-25" : undefined}
          />
        </div>
        <div className="min-w-36 flex-1">
          <Select
            label={`Report type of ${p.file.name}`}
            value={p.reportType}
            onChange={(e) => onChange({ reportType: e.target.value })}
            options={REPORT_TYPES.map((t) => ({ value: t.value, label: t.label }))}
          />
        </div>
        {onRemove ? (
          <Button variant="ghost" size="sm" aria-label={`Remove ${p.file.name}`} onClick={onRemove}>
            Remove
          </Button>
        ) : null}
      </div>
    </li>
  );
}

/** Its Fiscal year has a Report already: nothing is replaced until the reader says so (#183). */
export function ReplaceQuestion({
  existing,
  filename,
  onReplace,
}: {
  existing: ExistingReport;
  filename: string;
  onReplace: () => void;
}) {
  return (
    <div role="alert" className="flex flex-col items-start gap-2 text-xs text-fg">
      <StatusPill tone="warning">Not uploaded yet</StatusPill>
      <p>
        {existing.fiscal_year} already has a report here:{" "}
        <span className="font-medium">{existingReportName(existing)}</span>
        {existing.uploaded_at ? `, uploaded ${formatDateTime(existing.uploaded_at)}` : ""}. If you replace it, this
        file becomes its new version and its figures are used from then on. Otherwise leave it, or upload this file
        under another fiscal year.
      </p>
      <Button size="sm" aria-label={`Replace ${existingReportName(existing)} with ${filename}`} onClick={onReplace}>
        Replace the existing report
      </Button>
    </div>
  );
}
