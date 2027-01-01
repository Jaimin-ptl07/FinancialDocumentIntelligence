"use client";

/** A Company's Reports as its page asks for them: one request brings every
 *  Report with its status, so the page, its tabs and the upload drawer follow
 *  all of them with that one. */

import { useQueryClient } from "@tanstack/react-query";

import type { CompanyReport, Processing } from "@/lib/api/schema";
import { listCompanyReports } from "@/lib/api/v1client";
import { listPollInterval } from "@/lib/processing";

type ReportList = { reports: CompanyReport[] };

const FASTEST_POLL = 5_000;

export const companyReportsKey = (companyId: string) => ["company-reports", companyId] as const;

/** For `refetchInterval`: ask again while a Report of the list moves. */
export const pollReports =
  (fastest: number) =>
  (query: { state: { data?: ReportList } }): number | false =>
    listPollInterval((query.state.data?.reports ?? []).map((r) => r.processing), fastest);

export const companyReportsQuery = (companyId: string) => ({
  queryKey: companyReportsKey(companyId),
  queryFn: () => listCompanyReports(companyId),
  refetchInterval: pollReports(FASTEST_POLL),
});

/** Shows the status a Retry brought, then reads the list again. Null: the
 *  Report is gone. */
export function useReportChanged(companyId: string) {
  const client = useQueryClient();
  return async (docId: string, processing: Processing | null) => {
    const queryKey = companyReportsKey(companyId);
    // An older answer may still be on its way, and would undo this one.
    await client.cancelQueries({ queryKey });
    if (processing) {
      client.setQueryData<ReportList>(
        queryKey,
        (list) => list && { reports: list.reports.map((r) => (r.doc_id === docId ? { ...r, processing } : r)) },
      );
    }
    await client.invalidateQueries({ queryKey });
  };
}
