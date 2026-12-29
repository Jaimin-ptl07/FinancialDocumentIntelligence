"use client";

/** Confirm or correct a Report's Company and Fiscal year (S2.3) -- for a
 *  Report the registry is unsure of, or one uploaded into a Company whose
 *  CIN it contradicts (UX2, #83). Confirming files it under the Company it is
 *  shown with; correcting picks another. When that Company already has a Report
 *  for the Fiscal year (#183), the form says which one and its button says
 *  "Replace": nothing is replaced by a plain Confirm. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import { ErrorState } from "@/components/ui/Feedback";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import type { CompanyReport } from "@/lib/api/schema";
import { setReportCompany, setReportFiscalYear } from "@/lib/api/v1client";
import { existingReportName, existingReportOf } from "@/lib/filings";

/** Confirm or correct a Report's Company and Fiscal year. Confirming files
 *  it under the Company it is shown with; correcting picks another. */
export function ConfirmLink({
  report,
  companyId,
  onDone,
}: {
  report: CompanyReport;
  companyId: string;
  onDone: () => void;
}) {
  const queryClient = useQueryClient();
  const [fiscalYear, setFiscalYear] = useState(report.fiscal_year ?? "");
  const candidates = report.candidates?.companies ?? [];
  const [target, setTarget] = useState(report.company_id ?? companyId);
  // The Company and year last known to be taken, and by which Report.
  const [taken, setTaken] = useState(
    report.existing_report
      ? { company: report.company_id ?? companyId, fiscalYear: report.fiscal_year ?? "", by: report.existing_report }
      : null,
  );
  const replacing = taken && taken.company === target && taken.fiscalYear === fiscalYear ? taken.by : null;
  const save = useMutation({
    mutationFn: async () => {
      // A corrected year first: the Company is then checked for that year.
      let now = report;
      if (fiscalYear && fiscalYear !== report.fiscal_year) now = await setReportFiscalYear(report.doc_id, fiscalYear);
      if (target && (target !== now.company_id || now.link_status !== "linked")) {
        await setReportCompany(report.doc_id, target, replacing?.doc_id);
      }
      if (fiscalYear && now.fiscal_year_method !== "confirmed_by_invitee") {
        await setReportFiscalYear(report.doc_id, fiscalYear);
      }
    },
    onSuccess: onDone,
    onError: (error) => {
      const by = existingReportOf(error);
      if (by) setTaken({ company: target, fiscalYear, by });
    },
    // Also after an error: the year may have been saved before it.
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["company-reports"] });
      void queryClient.invalidateQueries({ queryKey: ["awaiting-confirmation"] });
    },
  });

  return (
    <form
      aria-label={`Confirm ${report.filename ?? report.doc_id}`}
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
      className="flex flex-wrap items-end gap-4"
    >
      {report.link_reason || report.fiscal_year_reason ? (
        <p className="basis-full text-sm text-fg-muted">
          {[report.link_reason, report.fiscal_year_reason].filter(Boolean).join(" ")}
        </p>
      ) : null}
      <div className="w-72 max-w-full">
        <Select label="Company" value={target} onChange={(e) => setTarget(e.target.value)}>
          <option value={companyId}>This company</option>
          {candidates
            .filter((c) => c.id !== companyId)
            .map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({c.cin})
              </option>
            ))}
        </Select>
      </div>
      <div className="w-36">
        <Input
          label="Fiscal year"
          className="tabular"
          value={fiscalYear}
          onChange={(e) => setFiscalYear(e.target.value)}
          placeholder="FY2025-26"
          pattern="FY\d{4}-\d{2}"
          title="As FY2025-26"
        />
      </div>
      <div className="flex items-center gap-2">
        <Button variant="primary" type="submit" busy={save.isPending} busyLabel="Saving">
          {replacing ? "Replace the existing report" : "Confirm"}
        </Button>
        <Button onClick={onDone}>Cancel</Button>
      </div>
      {replacing ? (
        <p role="status" className="basis-full text-sm text-fg">
          {replacing.fiscal_year} already has a report there:{" "}
          <span className="font-medium">{existingReportName(replacing)}</span>. If you replace it, this report&apos;s
          figures are used from then on. Otherwise choose another company or fiscal year.
        </p>
      ) : null}
      {save.isError && !existingReportOf(save.error) ? <ErrorState compact className="basis-full" title="This was not saved" error={save.error} /> : null}
    </form>
  );
}
