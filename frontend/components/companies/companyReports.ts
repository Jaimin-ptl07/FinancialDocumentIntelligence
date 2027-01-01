"use client";

/** A Company's Reports as its page asks for them: one request brings every
 *  Report with its status, so the page, its tabs and the upload drawer follow
 *  all of them with that one. */

import { type UseQueryResult, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import type { CompanyReport, Processing } from "@/lib/api/schema";
import { listCompanyReports } from "@/lib/api/v1client";
import { AFTER_FAILURE, isGone, listPollInterval } from "@/lib/processing";

type ReportList = { reports: CompanyReport[] };

const FASTEST_POLL = 5_000;

export const companyReportsKey = (companyId: string) => ["company-reports", companyId] as const;

/** For `refetchInterval`: ask again while a Report of the list moves, and
 *  after a failure, which may pass, less often. A Company that is gone stays so. */
export const pollReports =
  (fastest: number) =>
  (query: { state: { data?: ReportList; status: string; error: Error | null } }): number | false => {
    const { data, status, error } = query.state;
    if (status === "error") return isGone(error) ? false : AFTER_FAILURE;
    return listPollInterval((data?.reports ?? []).map((r) => r.processing), fastest);
  };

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

/** How a list stands for its reader. A later failure leaves the rows, `outdated`;
 *  `failed` is a list that never came, and stays so while it is asked for again. */
export function useListState({ data, error, isError, errorUpdateCount, refetch }: UseQueryResult<ReportList>) {
  const [lastError, setLastError] = useState(error);
  if (error && error !== lastError) setLastError(error);
  const [retrying, setRetrying] = useState(false);
  const failed = !data && errorUpdateCount > 0;
  return {
    loading: !data && !failed,
    failed,
    outdated: data !== undefined && isError,
    error: lastError,
    /** Only what the reader asked for: the page also asks by itself. */
    retrying,
    retry: () => {
      setRetrying(true);
      void refetch().finally(() => setRetrying(false));
    },
  };
}
