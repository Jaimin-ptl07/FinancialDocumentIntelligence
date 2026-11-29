"use client";

/** The trail above every gated page: section, then the record and the page
 *  inside it. A Company's crumb shows its name once known, sharing the
 *  ["company", id] query CompanyShell already makes, so it costs no extra
 *  request. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { getCompany } from "@/lib/api/v1client";
import { breadcrumbsFor } from "@/lib/navigation";

export function Breadcrumbs() {
  const pathname = usePathname();
  const crumbs = breadcrumbsFor(pathname);
  const companyId = crumbs.find((c) => c.companyId)?.companyId;
  const company = useQuery({
    queryKey: ["company", companyId],
    queryFn: () => getCompany(companyId!),
    enabled: Boolean(companyId),
  });
  if (crumbs.length === 0) return null;

  return (
    <nav aria-label="Breadcrumb" className="breadcrumbs">
      <ol>
        {crumbs.map((c, i) => {
          const label = c.companyId ? (company.data?.name ?? c.label) : c.label;
          const last = i === crumbs.length - 1;
          return (
            <li key={`${i}-${c.label}`}>
              {c.href && !last ? <Link href={c.href}>{label}</Link> : <span aria-current="page">{label}</span>}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
