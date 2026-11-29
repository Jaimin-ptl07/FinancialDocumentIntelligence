"use client";

/** Confirm or correct a Report's Company and Fiscal year (S2.3) -- for a
 *  Report the registry is unsure of, or one uploaded into a Company whose
 *  CIN it contradicts (UX2, #83). Confirming files it under the Company it is
 *  shown with; correcting picks another. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import type { CompanyReport } from "@/lib/api/schema";
import { setReportCompany, setReportFiscalYear } from "@/lib/api/v1client";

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
  const save = useMutation({
    mutationFn: async () => {
      if (target && (target !== report.company_id || report.link_status !== "linked")) {
        await setReportCompany(report.doc_id, target);
      }
      if (fiscalYear && (fiscalYear !== report.fiscal_year || report.fiscal_year_method !== "confirmed_by_invitee")) {
        await setReportFiscalYear(report.doc_id, fiscalYear);
      }
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["company-reports"] });
      void queryClient.invalidateQueries({ queryKey: ["awaiting-confirmation"] });
      onDone();
    },
  });

  return (
    <form
      aria-label={`Confirm ${report.filename ?? report.doc_id}`}
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
      className="flex items-end"
      style={{ gap: "var(--sp-4)", flexWrap: "wrap", padding: "var(--sp-2) 0" }}
    >
      {report.link_reason || report.fiscal_year_reason ? (
        <p style={{ flexBasis: "100%", fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
          {[report.link_reason, report.fiscal_year_reason].filter(Boolean).join(" ")}
        </p>
      ) : null}
      <label style={{ fontSize: "var(--text-xs)" }}>
        <span className="eyebrow">Company</span>
        <select className="input" value={target} onChange={(e) => setTarget(e.target.value)} style={{ marginTop: 2 }}>
          <option value={companyId}>This Company</option>
          {candidates
            .filter((c) => c.id !== companyId)
            .map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({c.cin})
              </option>
            ))}
        </select>
      </label>
      <label style={{ fontSize: "var(--text-xs)" }}>
        <span className="eyebrow">Fiscal year</span>
        <input
          className="input data"
          value={fiscalYear}
          onChange={(e) => setFiscalYear(e.target.value)}
          placeholder="FY2025-26"
          pattern="FY\d{4}-\d{2}"
          title="As FY2025-26"
          style={{ marginTop: 2, width: "12ch" }}
        />
      </label>
      <Button variant="primary" type="submit" disabled={save.isPending}>
        {save.isPending ? "Saving" : "Confirm"}
      </Button>
      <Button onClick={onDone}>
        Cancel
      </Button>
      {save.isError ? (
        <p role="alert" style={{ flexBasis: "100%", fontSize: "var(--text-xs)" }}>
          {(save.error as Error).message}
        </p>
      ) : null}
    </form>
  );
}
