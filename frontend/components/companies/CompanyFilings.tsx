"use client";

/** A Company's filings (UX2, #83): its Reports grouped by Fiscal year,
 *  newest first, each with its type, statement bases, how far its reading
 *  has got and its page count, and an actions menu -- open it, upload a new
 *  version, delete it. A Report uploaded here that prints another Company's
 *  CIN raises the awaiting-confirmation banner; it is never re-filed on its
 *  own. Add filing opens a drawer beside the list. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { AddFilingDrawer, useFilingUploads } from "@/components/companies/AddFilingDrawer";
import { ConfirmLink } from "@/components/companies/ConfirmLink";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusMark } from "@/components/ui/StatusMark";
import type { CompanyReport } from "@/lib/api/schema";
import { deleteCompanyReport, listCompanyReports } from "@/lib/api/v1client";
import { groupByFiscalYear, isReading, needsConfirmation, reportTypeLabel } from "@/lib/filings";

const COLUMNS = ["Report", "Type", "Basis", "Status", "Pages", "Actions"] as const;

export function CompanyFilings({ companyId }: { companyId: string }) {
  const confirmParam = useSearchParams().get("confirm");
  const [confirming, setConfirming] = useState<string | null>(confirmParam);
  const [drawer, setDrawer] = useState<{ open: boolean; replaces: CompanyReport | null }>({
    open: false,
    replaces: null,
  });
  const [deleting, setDeleting] = useState<CompanyReport | null>(null);
  const uploads = useFilingUploads(companyId);

  const reports = useQuery({
    queryKey: ["company-reports", companyId],
    queryFn: () => listCompanyReports(companyId),
    // While anything is being read, its row's status follows along.
    refetchInterval: (query) => ((query.state.data?.reports ?? []).some(isReading) ? 5_000 : false),
  });
  const list = reports.data?.reports ?? [];
  const groups = groupByFiscalYear(list);
  const awaiting = list.filter(needsConfirmation);

  return (
    <div style={{ padding: "var(--sp-6) var(--sp-8)", display: "grid", gap: "var(--sp-5)", alignContent: "start" }}>
      <div className="flex items-baseline justify-between" style={{ gap: "var(--sp-4)" }}>
        <h2 className="eyebrow">Filings by Fiscal year</h2>
        <Button variant="primary" onClick={() => setDrawer({ open: true, replaces: null })}>
          Add filing
        </Button>
      </div>

      {awaiting.length > 0 ? (
        <section
          aria-label="Awaiting confirmation"
          className="sheet-flat"
          style={{
            padding: "var(--sp-4)",
            background: "var(--state-awaiting-bg)",
            borderColor: "var(--state-awaiting-line)",
          }}
        >
          <StatusMark state="awaiting" label="Awaiting your confirmation" />
          <p style={{ fontSize: "var(--text-sm)", marginTop: "var(--sp-1)" }}>
            {awaiting.length === 1 ? "One Report" : `${awaiting.length} Reports`} could not be filed here with
            certainty. Nothing is moved until you confirm or correct each one&apos;s Company.
          </p>
          <ul style={{ marginTop: "var(--sp-2)", display: "grid", gap: "var(--sp-1)" }}>
            {awaiting.map((r) => (
              <li key={r.doc_id} className="flex items-baseline" style={{ gap: "var(--sp-2)", fontSize: "var(--text-sm)", flexWrap: "wrap" }}>
                <span style={{ fontWeight: "var(--weight-semibold)" }}>{r.filename ?? r.doc_key ?? r.doc_id}</span>
                <span style={{ color: "var(--ink-soft)" }}>— {r.link_reason ?? "needs a check"}</span>
                <Button size="sm" onClick={() => setConfirming(r.doc_id)}>
                  Review
                </Button>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {reports.isError ? (
        <p role="alert" className="sheet" style={{ padding: "var(--sp-4)" }}>
          {(reports.error as Error).message}
        </p>
      ) : null}
      {reports.isPending ? <p style={{ color: "var(--ink-soft)" }}>Loading filings…</p> : null}
      {reports.isSuccess && list.length === 0 ? (
        <EmptyState
          eyebrow="Filings"
          title="No annual reports yet"
          description="Add this Company's annual reports -- several years at once if you have them. Each is read and filed under its Fiscal year."
          action={
            <Button variant="primary" onClick={() => setDrawer({ open: true, replaces: null })}>
              Add filing
            </Button>
          }
        />
      ) : null}

      {groups.map((g) => (
        <section key={g.fiscalYear ?? "undated"} aria-label={g.fiscalYear ?? "Fiscal year not known yet"}>
          <h3 className="data" style={{ fontSize: "var(--text-md)", marginBottom: "var(--sp-2)" }}>
            {g.fiscalYear ?? "Fiscal year not known yet"}
          </h3>
          <div className="table-scroll sheet">
            <table className="ledger-table">
              <caption className="sr-only">{`Filings for ${g.fiscalYear ?? "an unknown Fiscal year"}`}</caption>
              <thead>
                <tr>
                  {COLUMNS.map((c) => (
                    <th key={c} scope="col" className={c === "Pages" ? "num" : undefined}>
                      {c}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {g.reports.map((r) => (
                  <FilingRow
                    key={r.doc_id}
                    companyId={companyId}
                    report={r}
                    confirming={confirming === r.doc_id}
                    onConfirm={() => setConfirming(confirming === r.doc_id ? null : r.doc_id)}
                    onReupload={() => setDrawer({ open: true, replaces: r })}
                    onDelete={() => setDeleting(r)}
                  />
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ))}

      <AddFilingDrawer
        open={drawer.open}
        replaces={drawer.replaces}
        uploads={uploads}
        onClose={() => setDrawer({ open: false, replaces: null })}
      />
      {deleting ? (
        <DeleteFiling companyId={companyId} report={deleting} onClose={() => setDeleting(null)} />
      ) : null}
    </div>
  );
}

/** How far a Report's reading has got, as a state: ready, being read (with
 *  stages done), failed at a stage, or awaiting the Invitee. */
export function FilingStatus({ report: r }: { report: CompanyReport }) {
  if (needsConfirmation(r)) return <StatusMark state="awaiting" label="Awaiting confirmation" />;
  if (r.processing_status === "failed") {
    return <StatusMark state="failed" label={r.failed_stage ? `Failed at ${r.failed_stage}` : "Failed"} />;
  }
  if (r.processing_status === "ready") return <StatusMark state="verified" label="Ready" />;
  return (
    <StatusMark
      state="running"
      label={r.stages_total ? `Reading · ${r.stages_done}/${r.stages_total}` : "Reading"}
    />
  );
}

function FilingRow({
  companyId,
  report: r,
  confirming,
  onConfirm,
  onReupload,
  onDelete,
}: {
  companyId: string;
  report: CompanyReport;
  confirming: boolean;
  onConfirm: () => void;
  onReupload: () => void;
  onDelete: () => void;
}) {
  const href = `/companies/${companyId}/reports/${r.doc_id}`;
  return (
    <>
      <tr>
        <td>
          <Link href={href} style={{ fontWeight: "var(--weight-semibold)" }}>
            {r.filename ?? r.doc_key ?? r.doc_id}
          </Link>
          {r.version && r.version > 1 ? (
            <span className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-faint)" }}>
              {" "}v{r.version}
            </span>
          ) : null}
        </td>
        <td style={{ fontSize: "var(--text-sm)" }}>{reportTypeLabel(r.report_type)}</td>
        <td style={{ fontSize: "var(--text-sm)" }}>{r.bases_present.length ? r.bases_present.join(", ") : "—"}</td>
        <td>
          <FilingStatus report={r} />
          {needsConfirmation(r) ? (
            <Button size="sm" style={{ marginLeft: "var(--sp-2)" }} aria-expanded={confirming} onClick={onConfirm}>
              Review
            </Button>
          ) : null}
        </td>
        <td className="num data">{r.page_count ?? "—"}</td>
        <td>
          <RowActions
            label={r.filename ?? r.doc_id}
            href={href}
            onReupload={onReupload}
            onDelete={onDelete}
          />
        </td>
      </tr>
      {confirming ? (
        <tr>
          <td colSpan={COLUMNS.length} style={{ background: "var(--leaf-2)" }}>
            <ConfirmLink report={r} companyId={companyId} onDone={onConfirm} />
          </td>
        </tr>
      ) : null}
    </>
  );
}

/** A row's actions as a small menu: a button that opens a list of menu
 *  items, closed by Escape, by choosing one, or by clicking elsewhere. */
function RowActions({
  label,
  href,
  onReupload,
  onDelete,
}: {
  label: string;
  href: string;
  onReupload: () => void;
  onDelete: () => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);
  const choose = (action: () => void) => () => {
    setOpen(false);
    action();
  };
  const item = { display: "block", width: "100%", textAlign: "left", padding: "var(--sp-2) var(--sp-3)", fontSize: "var(--text-sm)" } as const;
  return (
    <div
      ref={box}
      style={{ position: "relative" }}
      onKeyDown={(e) => {
        if (e.key === "Escape" && open) {
          e.stopPropagation();
          setOpen(false);
          toggle.current?.focus();
        }
      }}
    >
      <Button
        ref={toggle}
        size="sm"
        variant="ghost"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Actions for ${label}`}
        onClick={() => setOpen(!open)}
      >
        ⋯
      </Button>
      {open ? (
        <ul
          role="menu"
          aria-label={`Actions for ${label}`}
          className="sheet"
          style={{
            position: "absolute",
            right: 0,
            zIndex: "var(--z-menu)",
            minWidth: "14rem",
            background: "var(--raised)",
            boxShadow: "var(--elev-2)",
            padding: "var(--sp-1) 0",
          }}
        >
          <li role="none">
            <Link role="menuitem" href={href} style={item} onClick={() => setOpen(false)}>
              Open viewer
            </Link>
          </li>
          <li role="none">
            <button role="menuitem" type="button" style={item} onClick={choose(onReupload)}>
              Re-upload as new version
            </button>
          </li>
          <li role="none">
            <button role="menuitem" type="button" style={item} onClick={choose(onDelete)}>
              Delete
            </button>
          </li>
        </ul>
      ) : null}
    </div>
  );
}

function DeleteFiling({ companyId, report, onClose }: { companyId: string; report: CompanyReport; onClose: () => void }) {
  const queryClient = useQueryClient();
  const remove = useMutation({
    mutationFn: () => deleteCompanyReport(companyId, report.doc_id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["company-reports", companyId] });
      void queryClient.invalidateQueries({ queryKey: ["companies"] });
      onClose();
    },
  });
  const name = report.filename ?? report.doc_id;
  return (
    <Dialog
      open
      onClose={onClose}
      title="Delete this filing?"
      description={`${name}${report.version ? ` (version ${report.version})` : ""} and everything read from it -- its pages, tables and figures -- are removed. This cannot be undone.`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger" busy={remove.isPending} busyLabel="Deleting" onClick={() => remove.mutate()}>
            Delete filing
          </Button>
        </>
      }
    >
      {remove.isError ? (
        <p role="alert" className="field-error">
          {(remove.error as Error).message}
        </p>
      ) : null}
    </Dialog>
  );
}
