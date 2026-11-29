"use client";

/** A Company's frame: its identity and the six places its research lives
 *  (S9, #38) -- Overview, Reports, Financial data, Extraction, Research and
 *  Research reports. The active tab carries the ink inset rule, as the
 *  navigation does. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { getCompany } from "@/lib/api/v1client";

export const COMPANY_TABS = [
  { slug: "", label: "Overview" },
  { slug: "reports", label: "Reports" },
  { slug: "financials", label: "Financial data" },
  { slug: "extraction", label: "Extraction" },
  { slug: "research", label: "Research" },
  { slug: "research-reports", label: "Research reports" },
] as const;

export function CompanyShell({ companyId, children }: { companyId: string; children: React.ReactNode }) {
  const pathname = usePathname();
  const company = useQuery({ queryKey: ["company", companyId], queryFn: () => getCompany(companyId) });
  const base = `/companies/${companyId}`;
  const current = pathname.slice(base.length).split("/")[1] ?? "";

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
        <h1 className="display" style={{ fontSize: "var(--text-xl)" }}>
          {company.data?.name ?? (company.isError ? "Company not found" : "…")}
        </h1>
        {company.data ? (
          <div className="data" style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", marginTop: "var(--sp-1)" }}>
            CIN {company.data.cin}
          </div>
        ) : null}
        {company.isError ? (
          <p role="alert" style={{ fontSize: "var(--text-sm)", marginTop: "var(--sp-1)" }}>
            {(company.error as Error).message}
          </p>
        ) : null}
        <nav aria-label="Company sections" style={{ marginTop: "var(--sp-4)" }}>
          <ul className="flex" style={{ gap: "var(--sp-1)", overflowX: "auto" }}>
            {COMPANY_TABS.map((t) => {
              const active = t.slug === current;
              return (
                <li key={t.slug} style={{ flex: "none" }}>
                  <Link
                    href={t.slug ? `${base}/${t.slug}` : base}
                    aria-current={active ? "page" : undefined}
                    style={{
                      display: "block",
                      padding: "var(--sp-2) var(--sp-3)",
                      fontSize: "var(--text-sm)",
                      fontWeight: active ? 600 : 400,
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
      <div style={{ flex: 1, minHeight: 0 }}>{children}</div>
    </div>
  );
}
