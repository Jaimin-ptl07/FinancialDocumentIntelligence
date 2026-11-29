"use client";

/** Add filing (UX2, #83): annual reports dropped into a Company, several
 *  years at once. Each file gets its own Fiscal year (pre-filled from its
 *  name when it says one) and report type, is uploaded into the Company and
 *  starts reading; its stages are then followed live, file by file.
 *
 *  The drawer is not modal, and the uploads live in the Company page
 *  (`useFilingUploads`), not in the drawer: closing it, or working beside
 *  it, never loses track of a file still being read. Replaces the interim
 *  "Add a filing" dialog #82 put on Companies. */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";

import { Button } from "@/components/ui/Button";
import { Drawer } from "@/components/ui/Drawer";
import { FileDrop } from "@/components/ui/FileDrop";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import { StatusMark } from "@/components/ui/StatusMark";
import { getStages } from "@/lib/api";
import type { CompanyReport } from "@/lib/api/schema";
import { uploadCompanyReport } from "@/lib/api/v1client";
import { REPORT_TYPES, fiscalYearLabel, guessFiscalYear } from "@/lib/filings";
import { formatBytes } from "@/lib/format";
import { STAGES, TERMINAL_STAGE } from "@/lib/stages";

export interface UploadItem {
  key: string;
  filename: string;
  fiscalYear: string | null;
  status: "uploading" | "uploaded" | "failed";
  error?: string;
  docId?: string;
  /** False: the same bytes were already this Company's Report. */
  created?: boolean;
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
        ...all,
      ]);
      return Promise.all(
        files.map(async (f) => {
          try {
            const done = await uploadCompanyReport(companyId, f.file, {
              fiscalYear: fiscalYearLabel(f.fiscalYear),
              reportType: f.reportType,
              replaces,
            });
            patch(f.key, { status: "uploaded", docId: done.report.doc_id, created: done.created });
          } catch (error) {
            patch(f.key, { status: "failed", error: (error as Error).message });
          } finally {
            void queryClient.invalidateQueries({ queryKey: ["company-reports", companyId] });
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
  return { items, start, clearFinished };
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
          : "Annual report PDFs, one or several years at once. Each is filed under this Company and read stage by stage; you can keep working while they run."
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
      style={{ display: "grid", gap: "var(--sp-4)" }}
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
        <ul aria-label="Files to upload" style={{ display: "grid", gap: "var(--sp-3)" }}>
          {pending.map((p) => (
            <li key={p.key} className="sheet-flat" style={{ padding: "var(--sp-3)" }}>
              <div className="flex items-baseline justify-between" style={{ gap: "var(--sp-3)" }}>
                <span className="data" style={{ fontSize: "var(--text-sm)", overflowWrap: "anywhere" }}>
                  {p.file.name}
                </span>
                <span style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", flex: "none" }}>
                  {formatBytes(p.file.size)}
                </span>
              </div>
              <div className="flex items-end" style={{ gap: "var(--sp-3)", marginTop: "var(--sp-2)", flexWrap: "wrap" }}>
                <div style={{ flex: "1 1 9rem" }}>
                  <Input
                    label={`Fiscal year of ${p.file.name}`}
                    className="data"
                    value={p.fiscalYear}
                    placeholder="FY2024-25"
                    onChange={(e) => change(p.key, { fiscalYear: e.target.value })}
                    hint={p.fiscalYear ? undefined : "Read from the Report when left empty"}
                    error={tried && invalid(p) ? "Write it as FY2024-25" : undefined}
                  />
                </div>
                <div style={{ flex: "1 1 9rem" }}>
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
  if (uploads.items.length === 0) return null;
  return (
    <section aria-label="Uploads" style={{ marginTop: "var(--sp-6)" }}>
      <div className="flex items-baseline justify-between" style={{ marginBottom: "var(--sp-2)" }}>
        <h3 className="eyebrow">Uploads</h3>
        {uploads.items.some((i) => i.status !== "uploading") ? (
          <Button variant="ghost" size="sm" onClick={uploads.clearFinished}>
            Clear finished
          </Button>
        ) : null}
      </div>
      <ul style={{ display: "grid", gap: "var(--sp-2)" }}>
        {uploads.items.map((item) => (
          <li key={item.key} aria-label={item.filename} className="sheet-flat" style={{ padding: "var(--sp-3)" }}>
            <div className="flex items-baseline justify-between" style={{ gap: "var(--sp-3)" }}>
              <span className="data" style={{ fontSize: "var(--text-sm)", overflowWrap: "anywhere" }}>
                {item.filename}
              </span>
              <span className="data" style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", flex: "none" }}>
                {item.fiscalYear ?? "year from the Report"}
              </span>
            </div>
            <div style={{ marginTop: "var(--sp-1)" }}>
              {item.status === "uploading" ? <StatusMark state="running" label="Uploading" /> : null}
              {item.status === "failed" ? (
                <p role="alert" style={{ fontSize: "var(--text-xs)" }}>
                  <StatusMark state="failed" label="Not uploaded" /> {item.error}
                </p>
              ) : null}
              {item.status === "uploaded" && item.docId ? (
                item.created === false ? (
                  <StatusMark state="neutral" label="Already filed here: the same file" />
                ) : (
                  <ReadingProgress docId={item.docId} />
                )
              ) : null}
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** One Report's reading, followed stage by stage (the same stage polling
 *  the Report pages use). Stops on its own once the last stage settles or
 *  any stage fails -- never a silent give-up that looks like success. */
export function ReadingProgress({ docId }: { docId: string }) {
  const { data } = useQuery({
    queryKey: ["stages", docId],
    queryFn: () => getStages(docId),
    refetchInterval: (query) => {
      const stages = query.state.data?.stages ?? [];
      const failed = stages.some((s) => s.status === "failed");
      const finished = stages.find((s) => s.name === TERMINAL_STAGE)?.status === "done";
      return failed || finished ? false : 2_000;
    },
  });
  const stages = data?.stages ?? [];
  const done = stages.filter((s) => s.status === "done").length;
  const failed = stages.find((s) => s.status === "failed");
  const finished = stages.find((s) => s.name === TERMINAL_STAGE)?.status === "done";
  return (
    <div className="flex items-baseline" style={{ gap: "var(--sp-3)", flexWrap: "wrap" }}>
      <StatusMark
        state={finished ? "verified" : failed ? "failed" : "running"}
        label={finished ? "Read" : failed ? `Stopped at ${failed.name}` : "Reading"}
      />
      <span className="data" style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
        {done}/{STAGES.length} stages
      </span>
      {failed?.error ? (
        <span style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>{failed.error}</span>
      ) : null}
    </div>
  );
}
