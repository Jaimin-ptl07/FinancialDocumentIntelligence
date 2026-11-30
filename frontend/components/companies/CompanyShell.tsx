"use client";

/** A Company's frame (S9, #38; UX2, #83): its identity -- name, CIN, sector
 *  and the aliases and exchange codes it is known by, with Edit -- and its
 *  three sub-tabs: Filings (its Reports by Fiscal year), Financials and
 *  Research. The Company's Extraction tab moved to Schemas & Extraction
 *  (#86/#87): "Extraction results" opens the schema's Extraction tab
 *  narrowed to this Company. The active tab carries the ink inset rule, as
 *  the navigation does. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";

import { EditCompanyDialog } from "@/components/companies/CompanyForm";
import { CompanyExtractionLink } from "@/components/extraction/CompanyExtraction";
import { Button } from "@/components/ui/Button";
import { getCompany, listIdentifiers } from "@/lib/api/v1client";

export const COMPANY_TABS: readonly { slug: string; label: string; also: readonly string[] }[] = [
  // The Company page itself; a Report opened from it (reports/[docId]) stays
  // under Filings.
  { slug: "", label: "Filings", also: ["reports"] },
  { slug: "financials", label: "Financials", also: [] },
  { slug: "research", label: "Research", also: ["research-reports"] },
];

export function CompanyShell({ companyId, children }: { companyId: string; children: React.ReactNode }) {
  const pathname = usePathname();
  const company = useQuery({ queryKey: ["company", companyId], queryFn: () => getCompany(companyId) });
  const identifiers = useQuery({ queryKey: ["identifiers", companyId], queryFn: () => listIdentifiers(companyId) });
  const [editing, setEditing] = useState(false);
  const base = `/companies/${companyId}`;
  const current = pathname.slice(base.length).split("/")[1] ?? "";
  const known = (identifiers.data?.identifiers ?? []).map((i) => i.value);

  return (
    <div className="flex flex-col" style={{ minHeight: "calc(100vh - var(--chrome-h))" }}>
      <header
        style={{
          padding: "var(--sp-5) var(--sp-8) 0",
          background: "var(--leaf)",
          borderBottom: "var(--hairline)",
        }}
      >
        {/* The trail (Companies / this Company / page) is the shell's
            breadcrumb bar (components/shell/Breadcrumbs). */}
        <div className="flex items-start justify-between" style={{ gap: "var(--sp-4)" }}>
          <div style={{ minWidth: 0 }}>
            <h1 className="display" style={{ fontSize: "var(--text-xl)" }}>
              {company.data?.name ?? (company.isError ? "Company not found" : "…")}
            </h1>
            {company.data ? (
              <div
                className="flex"
                style={{
                  gap: "var(--sp-3)",
                  flexWrap: "wrap",
                  fontSize: "var(--text-xs)",
                  color: "var(--ink-soft)",
                  marginTop: "var(--sp-1)",
                }}
              >
                <span className="data">CIN {company.data.cin}</span>
                {company.data.sector ? <span>{company.data.sector}</span> : null}
                {known.length ? <span>Also known as {known.join(", ")}</span> : null}
              </div>
            ) : null}
          </div>
          {company.data ? (
            <div className="flex items-center" style={{ gap: "var(--sp-2)" }}>
              <CompanyExtractionLink companyId={companyId} />
              <Button size="sm" onClick={() => setEditing(true)}>
                Edit
              </Button>
            </div>
          ) : null}
        </div>
        {company.isError ? (
          <p role="alert" style={{ fontSize: "var(--text-sm)", marginTop: "var(--sp-1)" }}>
            {(company.error as Error).message}
          </p>
        ) : null}
        <nav aria-label="Company sections" style={{ marginTop: "var(--sp-4)" }}>
          <ul className="flex" style={{ gap: "var(--sp-1)", overflowX: "auto" }}>
            {COMPANY_TABS.map((t) => {
              const active = t.slug === current || t.also.includes(current);
              return (
                <li key={t.slug} style={{ flex: "none" }}>
                  <Link
                    href={t.slug ? `${base}/${t.slug}` : base}
                    aria-current={active ? "page" : undefined}
                    style={{
                      display: "block",
                      padding: "var(--sp-2) var(--sp-3)",
                      fontSize: "var(--text-sm)",
                      fontWeight: active ? "var(--weight-semibold)" : "var(--weight-regular)",
                      color: active ? "var(--ink)" : "var(--ink-soft)",
                      boxShadow: active ? "inset 0 -2px 0 0 var(--ink)" : undefined,
                    }}
                  >
                    {t.label}
                  </Link>
                </li>
              );
            })}
          </ul>
        </nav>
      </header>
      {editing && company.data ? (
        <EditCompanyDialog company={company.data} onClose={() => setEditing(false)} />
      ) : null}
      <div style={{ flex: 1, minHeight: 0 }}>{children}</div>
    </div>
  );
}
