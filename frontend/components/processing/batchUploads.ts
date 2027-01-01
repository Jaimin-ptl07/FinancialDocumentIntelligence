"use client";

/** PDFs on their way into a Batch, kept by its page: a few at a time, the
 *  others wait their turn. Leaving the page drops those that wait. */

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { companyReportsKey } from "@/components/companies/companyReports";
import type { PendingFile } from "@/components/companies/uploadParts";
import type { ExistingReport } from "@/lib/api/schema";
import { uploadCompanyReport } from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import { useBatchCache, wordsOf } from "@/lib/batches";
import { existingReportOf, fiscalYearLabel } from "@/lib/filings";

/** As many as one API process takes at once (`BATCH_UPLOADS_AT_ONCE`). */
const AT_ONCE = 4;

const SEND_AGAIN = "Send it again: the same file is never filed twice.";

export interface BatchUpload {
  pending: PendingFile;
  company: { id: string; name: string };
  status: "waiting" | "uploading" | "added" | "refused" | "failed";
  /** FDI had this very file. */
  known?: boolean;
  /** Why it is not in the Batch, or was not taken. */
  reason?: string;
  /** No answer came: the same file can be sent again. */
  again?: boolean;
  existing?: ExistingReport;
}

type Job = Pick<BatchUpload, "pending" | "company"> & { replaces?: string };

export type BatchUploads = ReturnType<typeof useBatchUploads>;

export function useBatchUploads(batchId: string) {
  const client = useQueryClient();
  const cache = useBatchCache(batchId);
  const [items, setItems] = useState<BatchUpload[]>([]);
  const queue = useRef<Job[]>([]);
  const underWay = useRef(0);
  // Kept here too, so that Start can wait for them. Those chosen are of this Company.
  const [companyId, setCompanyId] = useState<string | null>(null);
  const [chosen, setChosen] = useState<PendingFile[]>([]);

  async function send({ pending, company, replaces }: Job): Promise<Partial<BatchUpload>> {
    try {
      const done = await uploadCompanyReport(company.id, pending.file, {
        fiscalYear: fiscalYearLabel(pending.fiscalYear), reportType: pending.reportType, replaces, batchId,
      });
      return done.batch_refused
        ? { status: "refused", reason: done.batch_refused }
        : { status: "added", known: !done.created };
    } catch (error) {
      const reason = wordsOf(error);
      return {
        status: "failed", existing: existingReportOf(error) ?? undefined, again: reason === null,
        reason: reason ?? `${error instanceof ApiError ? "The file could not be taken." : "No answer came."} ${SEND_AGAIN}`,
      };
    }
  }

  function pump() {
    while (underWay.current < AT_ONCE) {
      const job = queue.current.shift();
      if (!job) return;
      underWay.current += 1;
      const patch = (change: Partial<BatchUpload>) =>
        setItems((all) => all.map((i) => (i.pending.key === job.pending.key ? { ...i, ...change } : i)));
      patch({ status: "uploading" });
      void send(job).then((change) => {
        patch(change);
        underWay.current -= 1;
        cache.readAgain();
        void client.invalidateQueries({ queryKey: companyReportsKey(job.company.id) });
        void client.invalidateQueries({ queryKey: ["companies"] });
        pump();
      });
    }
  }

  const start = (jobs: Job[]) => {
    const keys = new Set(jobs.map((j) => j.pending.key));
    setItems((all) => [
      // A file sent again takes the place of its first attempt.
      ...all.filter((i) => !keys.has(i.pending.key)),
      ...jobs.map(({ pending, company }) => ({ pending, company, status: "waiting" as const })),
    ]);
    queue.current.push(...jobs);
    pump();
  };

  useEffect(() => () => { queue.current = []; }, []);

  const left = items.filter((i) => i.status === "waiting" || i.status === "uploading").length;
  // A reload would lose those that wait.
  useEffect(() => {
    if (left === 0) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [left]);

  const chooseCompany = (id: string | null) => {
    setCompanyId(id);
    setChosen([]);
  };

  return { items, start, left, companyId, chooseCompany, chosen, setChosen };
}
