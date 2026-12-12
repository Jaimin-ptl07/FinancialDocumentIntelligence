"use client";

import { TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";

import { Button } from "@/components/ui/Button";
import type { CompanyReport } from "@/lib/api/schema";

const nameOf = (r: CompanyReport) => r.filename ?? r.doc_key ?? r.doc_id;
const reasonOf = (r: CompanyReport) => r.link_reason ?? r.fiscal_year_reason ?? "Needs a check.";
/** Where a waiting Report is confirmed: on its Company, or on the Report
 *  itself when it has no Company yet. */
const hrefOf = (r: CompanyReport) =>
  r.company_id ? `/companies/${r.company_id}?confirm=${r.doc_id}` : `/documents/${r.doc_id}`;

const LINK = "focus-ring rounded-sm font-medium text-fg underline underline-offset-2 hover:text-accent";

/** Reports that could not be filed with certainty and wait for the reader
 *  to confirm their Company or Fiscal year. One line; several open into a
 *  list. Nothing at all when none is waiting. */
export function AwaitingBanner({ reports }: { reports: readonly CompanyReport[] }) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  if (reports.length === 0) return null;
  const only = reports.length === 1 ? reports[0] : null;
  return (
    <section
      aria-label="Awaiting confirmation"
      className="flex flex-col gap-2 rounded-md border border-warning-line bg-warning-subtle px-3 py-2 text-sm text-fg"
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <TriangleAlert aria-hidden="true" className="size-4 shrink-0 text-warning" />
        {only ? (
          <p className="min-w-0 flex-1">
            <Link href={hrefOf(only)} className={LINK}>
              {nameOf(only)}
            </Link>{" "}
            needs its company or fiscal year confirmed. <span className="text-fg-muted">{reasonOf(only)}</span>
          </p>
        ) : (
          <>
            <p className="min-w-0 flex-1">
              <span className="tabular font-medium">{reports.length} reports</span> need their company or fiscal year
              confirmed.
            </p>
            <Button size="sm" aria-expanded={open} aria-controls={listId} onClick={() => setOpen(!open)}>
              {open ? "Hide" : "Review"}
            </Button>
          </>
        )}
      </div>
      {!only && open ? (
        <ul id={listId} className="flex flex-col gap-1 pl-7">
          {reports.map((r) => (
            <li key={r.doc_id} className="min-w-0">
              <Link href={hrefOf(r)} className={LINK}>
                {nameOf(r)}
              </Link>{" "}
              <span className="text-fg-muted">{reasonOf(r)}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
