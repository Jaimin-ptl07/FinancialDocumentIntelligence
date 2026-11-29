"use client";

/** The Report explorer (S9, #38; design §12): each of a Company's Reports
 *  with its Fiscal year, bases, processing status, page count, extraction
 *  status and the schemas it can be read with -- and, for a Report the
 *  registry is unsure of, a place to confirm or correct its Company and
 *  Fiscal year. */

import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";

import type { CompanyReport, ExtractionSchemaSummary } from "@/lib/api/schema";
import {
  getReportValues,
  listCompanyReports,
  listSchemas,
  setReportCompany,
  setReportFiscalYear,
} from "@/lib/api/v1client";
import { completeness } from "@/lib/extraction";

const PROCESSING: Record<string, string> = {
  ready: "Ready",
  processing: "Processing",
  failed: "Failed",
};

/** The schema an overview counts completeness against: the Invitee's own
 *  newest, else FDI's standard one. */
export function defaultSchema(schemas: readonly ExtractionSchemaSummary[]) {
  const published = schemas.filter((s) => s.latest_version !== null);
  return (
    published.find((s) => s.owned_by_me) ?? published.find((s) => s.is_standard) ?? published[0] ?? null
  );
}

export function CompanyReports({ companyId }: { companyId: string }) {
  const confirm = useSearchParams().get("confirm");
  const reports = useQuery({
    queryKey: ["company-reports", companyId],
    queryFn: () => listCompanyReports(companyId),
  });
  const schemas = useQuery({ queryKey: ["extraction-schemas"], queryFn: listSchemas });
  const schema = defaultSchema(schemas.data?.schemas ?? []);
  const list = reports.data?.reports ?? [];

  const values = useQueries({
    queries: list.map((r) => ({
      queryKey: ["report-values", r.doc_id, schema?.id],
      queryFn: () => getReportValues(r.doc_id, schema!.id),
      enabled: Boolean(schema) && r.processing_status === "ready",
    })),
  });

  return (
    <div style={{ padding: "var(--sp-6) var(--sp-8)" }}>
      {reports.isError ? <p role="alert">{(reports.error as Error).message}</p> : null}
      <table className="ledger-table sheet">
        <caption className="sr-only">Reports by Fiscal year</caption>
        <thead>
          <tr>
            <th scope="col">Fiscal year</th>
            <th scope="col">Report</th>
            <th scope="col">Bases</th>
            <th scope="col">Processing</th>
            <th scope="col" className="num">Pages</th>
            <th scope="col">Extraction{schema ? ` · ${schema.name}` : ""}</th>
            <th scope="col">Filed</th>
          </tr>
        </thead>
        <tbody>
          {list.map((r, i) => {
            const table = values[i]?.data;
            const done = table ? completeness(table) : null;
            return (
              <ReportRow
                key={r.doc_id}
                companyId={companyId}
                report={r}
                schemas={schemas.data?.schemas ?? []}
                extraction={
                  r.processing_status !== "ready"
                    ? "Not ready"
                    : done
                      ? `${done.read} of ${done.total} Fields read${done.review ? ` · ${done.review} to review` : ""}`
                      : values[i]?.isError
                        ? "Unavailable"
                        : schema
                          ? "…"
                          : "No schema"
                }
                openConfirm={confirm === r.doc_id}
              />
            );
          })}
          {reports.isSuccess && list.length === 0 ? (
            <tr>
              <td colSpan={7} style={{ color: "var(--ink-soft)" }}>
                No Reports are filed under this Company yet.
              </td>
            </tr>
          ) : null}
        </tbody>
      </table>
    </div>
  );
}

function ReportRow({
  companyId,
  report: r,
  schemas,
  extraction,
  openConfirm,
}: {
  companyId: string;
  report: CompanyReport;
  schemas: readonly ExtractionSchemaSummary[];
  extraction: string;
  openConfirm: boolean;
}) {
  const awaiting = r.link_status === "awaiting_confirmation" || r.fiscal_year_confidence === "low" || !r.fiscal_year;
  const [open, setOpen] = useState(openConfirm);
  return (
    <>
      <tr>
        <td className="data">{r.fiscal_year ?? "—"}</td>
        <td>
          <Link href={`/companies/${companyId}/reports/${r.doc_id}`} style={{ fontWeight: 600 }}>
            {r.filename ?? r.doc_key ?? r.doc_id}
          </Link>
          {r.version && r.version > 1 ? (
            <span className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-faint)" }}>
              {" "}v{r.version}
            </span>
          ) : null}
        </td>
        <td>{r.bases_present.length ? r.bases_present.join(", ") : "—"}</td>
        <td>
          <span style={{ textDecoration: r.processing_status === "failed" ? "line-through" : undefined }}>
            {PROCESSING[r.processing_status] ?? r.processing_status}
          </span>
        </td>
        <td className="num data">{r.page_count ?? "—"}</td>
        <td style={{ fontSize: "var(--text-xs)" }}>
          {extraction}
          {schemas.length > 1 ? (
            <div style={{ color: "var(--ink-faint)" }}>{schemas.length} schemas available</div>
          ) : null}
        </td>
        <td>
          {awaiting ? (
            <span style={{ textDecoration: "underline dotted", textUnderlineOffset: "3px", fontSize: "var(--text-xs)" }}>
              Awaiting confirmation
            </span>
          ) : (
            <span style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
              {r.link_method === "confirmed_by_invitee" || r.fiscal_year_method === "confirmed_by_invitee" ? "Confirmed" : "Filed"}
            </span>
          )}
          <button
            type="button"
            className="btn"
            style={{ marginLeft: "var(--sp-2)", padding: "0 var(--sp-2)", fontSize: "var(--text-2xs)" }}
            aria-expanded={open}
            onClick={() => setOpen(!open)}
          >
            {awaiting ? "Confirm" : "Correct"}
          </button>
        </td>
      </tr>
      {open ? (
        <tr>
          <td colSpan={7} style={{ background: "var(--leaf-2)" }}>
            <ConfirmLink report={r} companyId={companyId} onDone={() => setOpen(false)} />
          </td>
        </tr>
      ) : null}
    </>
  );
}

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
      <button type="submit" className="btn btn-primary" disabled={save.isPending}>
        {save.isPending ? "Saving" : "Confirm"}
      </button>
      <button type="button" className="btn" onClick={onDone}>
        Cancel
      </button>
      {save.isError ? (
        <p role="alert" style={{ flexBasis: "100%", fontSize: "var(--text-xs)" }}>
          {(save.error as Error).message}
        </p>
      ) : null}
    </form>
  );
}
