"use client";

/** Fills a draft, one Company at a time: with Reports FDI holds already, and
 *  with new PDFs. */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { companyReportsKey } from "@/components/companies/companyReports";
import { PendingFileRow, ReplaceQuestion, type PendingFile, hasBadYear, pendingFile } from "@/components/companies/uploadParts";
import { Button } from "@/components/ui/Button";
import { Combobox } from "@/components/ui/Combobox";
import { ErrorState } from "@/components/ui/Feedback";
import { FileDrop } from "@/components/ui/FileDrop";
import { SkeletonText } from "@/components/ui/Skeleton";
import { StatusPill, type PillTone } from "@/components/ui/StatusPill";
import type { CompanyReport, RefusedReport } from "@/lib/api/schema";
import { addBatchReports, listCompanies, listCompanyReports } from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import { useBatchCache } from "@/lib/batches";
import { fiscalYearLabel } from "@/lib/filings";

import { announce } from "./Announcements";
import { problemText, reportsWord } from "./batchParts";
import type { BatchUpload, useBatchUploads } from "./batchUploads";

type Company = BatchUpload["company"];

export function AddReports({ batchId, uploads }: { batchId: string; uploads: ReturnType<typeof useBatchUploads> }) {
  const [companyId, setCompanyId] = useState<string | null>(null);
  const companies = useQuery({ queryKey: ["companies", ""], queryFn: () => listCompanies() });
  const company = companies.data?.companies.find((c) => c.id === companyId);
  return (
    <section aria-labelledby="add-title" className="flex flex-col gap-4 rounded-lg border border-line bg-surface-1 p-4">
      <div>
        <h2 id="add-title" className="text-base font-semibold text-fg">Add Reports</h2>
        <p className="max-w-prose text-sm text-fg-muted">
          Choose a Company, add its Reports, then go on with the next one. Nothing is processed until you start the Batch.
        </p>
      </div>
      {companies.isError && !companies.data ? (
        <ErrorState compact title="The Companies did not load" error={companies.error} retrying={companies.isFetching}
          onRetry={() => void companies.refetch()} />
      ) : (
        <Combobox className="max-w-sm" label="Company" showLabel placeholder="Choose a Company" searchPlaceholder="Find a Company"
          emptyText="No such Company. Create it under Companies." loading={companies.isPending} value={companyId}
          onChange={setCompanyId}
          options={(companies.data?.companies ?? []).map((c) => ({ value: c.id, label: c.name }))} />
      )}
      {company ? (
        // Keyed: what was chosen for one Company is not sent for another.
        <div key={company.id} className="grid items-start gap-6 lg:grid-cols-2">
          <HeldReports batchId={batchId} company={company} />
          <NewPdfs company={company}
            onUpload={(files) => uploads.start(files.map((pending) => ({ pending, company: { id: company.id, name: company.name } })))} />
        </div>
      ) : null}
      <Uploads uploads={uploads} />
    </section>
  );
}

// ------------------------------------------------------ Reports FDI holds already

const nameOf = (r: CompanyReport) => r.filename ?? r.doc_id;

interface Added {
  added: number;
  refused: readonly RefusedReport[];
  problem?: string;
}

/** None was added: each with its reason, or what went wrong. */
function noneAdded(error: unknown): Added {
  const body = error instanceof ApiError ? (error.problem as { refused?: RefusedReport[] } | undefined) : undefined;
  return body?.refused?.length
    ? { added: 0, refused: body.refused }
    : { added: 0, refused: [], problem: problemText(error, "they may have been added") };
}

function HeldReports({ batchId, company }: { batchId: string; company: Company }) {
  const cache = useBatchCache(batchId);
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<Added | null>(null);
  const reports = useQuery({ queryKey: companyReportsKey(company.id), queryFn: () => listCompanyReports(company.id) });
  const list = reports.data?.reports ?? [];
  const ids = list.map((r) => r.doc_id).filter((id) => chosen.has(id));

  const toggle = (docId: string) =>
    setChosen((now) => {
      const next = new Set(now);
      if (!next.delete(docId)) next.add(docId);
      return next;
    });

  const add = async () => {
    setPending(true);
    setResult(null);
    let outcome: Added;
    try {
      const done = await addBatchReports(batchId, ids);
      outcome = { added: done.added.length, refused: done.refused };
    } catch (error) {
      outcome = noneAdded(error);
    }
    if (!outcome.problem) setChosen(new Set());
    setResult(outcome);
    setPending(false);
    cache.readAgain();
    const refused = outcome.refused.length > 0 ? ` ${reportsWord(outcome.refused.length)} refused.` : "";
    announce(`batch-${batchId}-added`, outcome.problem ?? `${addedWords(outcome.added)}${refused}`);
  };

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <h3 className="text-sm font-semibold text-fg">Reports FDI holds already</h3>
      {reports.isPending ? <div aria-busy="true" aria-label="Loading its Reports"><SkeletonText lines={3} /></div> : null}
      {reports.isError && !reports.data ? (
        <ErrorState compact title="Its Reports did not load" retrying={reports.isFetching} onRetry={() => void reports.refetch()} />
      ) : null}
      {reports.data && list.length === 0 ? <p className="text-sm text-fg-muted">FDI holds no Report of this Company.</p> : null}
      {list.length > 0 ? (
        <>
          <p className="text-xs text-fg-muted">The Batch makes only what a Report lacks. One that lacks nothing is refused.</p>
          <ul className="flex max-h-72 flex-col gap-2 overflow-y-auto p-1">
            {list.map((r) => (
              <li key={r.doc_id}>
                <label className="flex items-start gap-2 text-sm text-fg">
                  <input type="checkbox" className="focus-ring mt-1" checked={chosen.has(r.doc_id)} onChange={() => toggle(r.doc_id)} />
                  <span className="min-w-0 wrap-anywhere">
                    {nameOf(r)}
                    <span className="block text-xs text-fg-muted">
                      {[r.fiscal_year, r.processing.message].filter(Boolean).join(" · ")}
                    </span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
          <div>
            <Button disabled={ids.length === 0} busy={pending} busyLabel="Adding" onClick={() => void add()}>
              {ids.length > 0 ? `Add ${reportsWord(ids.length)}` : "Add chosen Reports"}
            </Button>
          </div>
        </>
      ) : null}
      {result ? <Result result={result} nameOf={(id) => nameOf(list.find((r) => r.doc_id === id) ?? ({ doc_id: id } as CompanyReport))} /> : null}
    </div>
  );
}

const addedWords = (n: number) => (n === 0 ? "No Report was added." : `${reportsWord(n)} added.`);

function Result({ result, nameOf: name }: { result: Added; nameOf: (docId: string) => string }) {
  if (result.problem) return <p className="text-sm text-fg">{result.problem}</p>;
  return (
    <div className="text-sm text-fg">
      <p className="font-medium">{addedWords(result.added)}</p>
      {result.refused.length > 0 ? (
        <ul className="list-disc pl-5 text-fg-muted">
          {result.refused.map((r) => <li key={r.doc_id} className="wrap-anywhere">{`${name(r.doc_id)}: ${r.reason}`}</li>)}
        </ul>
      ) : null}
    </div>
  );
}

// --------------------------------------------------------------------- new PDFs

const pdfs = (n: number) => `${n} PDF${n === 1 ? "" : "s"}`;

function NewPdfs({ company, onUpload }: { company: Company; onUpload: (files: PendingFile[]) => void }) {
  const [files, setFiles] = useState<PendingFile[]>([]);
  const [tried, setTried] = useState(false);
  const upload = () => {
    setTried(true);
    if (files.some(hasBadYear)) return;
    onUpload(files);
    setFiles([]);
    setTried(false);
  };
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <h3 className="text-sm font-semibold text-fg">New PDFs</h3>
      <FileDrop label={`Annual report PDFs of ${company.name}`} accept="application/pdf,.pdf" multiple files={[]}
        onFiles={(more) => setFiles((now) => [...now, ...more.map((f) => pendingFile(f))])}
        hint={`PDF only, all of ${company.name}`} />
      {files.length > 0 ? (
        <>
          <ul aria-label="PDFs to upload" className="flex flex-col gap-3">
            {files.map((p) => (
              <PendingFileRow key={p.key} pending={p} tried={tried}
                onChange={(next) => setFiles((now) => now.map((q) => (q.key === p.key ? { ...q, ...next } : q)))}
                onRemove={() => setFiles((now) => now.filter((q) => q.key !== p.key))} />
            ))}
          </ul>
          <div><Button onClick={upload}>Upload {pdfs(files.length)}</Button></div>
        </>
      ) : null}
    </div>
  );
}

const UPLOAD: Record<BatchUpload["status"], { label: string; tone: PillTone }> = {
  waiting: { label: "Waiting to be uploaded", tone: "pending" },
  uploading: { label: "Uploading", tone: "running" },
  added: { label: "Added", tone: "positive" },
  refused: { label: "Not added", tone: "warning" },
  failed: { label: "Not uploaded", tone: "negative" },
};

function Uploads({ uploads }: { uploads: ReturnType<typeof useBatchUploads> }) {
  if (uploads.items.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      <h3 className="text-sm font-semibold text-fg">Uploads</h3>
      {uploads.left > 0 ? <p className="text-xs text-fg-muted">Keep this page open until they are uploaded.</p> : null}
      <ul aria-label="Uploads into the Batch" className="flex flex-col divide-y divide-line">
        {uploads.items.map((item) => <Upload key={item.pending.key} item={item} onSend={(replaces) => uploads.start([{ ...item, replaces }])} />)}
      </ul>
    </div>
  );
}

function Upload({ item, onSend }: { item: BatchUpload; onSend: (replaces?: string) => void }) {
  const { pending, company, status } = item;
  const name = pending.file.name;
  return (
    <li className="flex flex-col items-start gap-1 py-2 text-sm">
      <span className="wrap-anywhere text-fg">
        {name}
        <span className="block text-xs text-fg-muted">{company.name} · {fiscalYearLabel(pending.fiscalYear) ?? "Year from the report"}</span>
      </span>
      {item.existing ? (
        <ReplaceQuestion existing={item.existing} filename={name} onReplace={() => onSend(item.existing!.doc_id)} />
      ) : (
        <>
          <StatusPill tone={UPLOAD[status].tone}>{UPLOAD[status].label}</StatusPill>
          {item.known ? <p className="text-xs text-fg-muted">FDI held this file already. The Batch makes what it lacks.</p> : null}
          {item.reason ? <p role="alert" className="text-xs text-fg">{item.reason}</p> : null}
          {item.again ? <Button size="sm" aria-label={`Send ${name} again`} onClick={() => onSend()}>Send again</Button> : null}
        </>
      )}
    </li>
  );
}
