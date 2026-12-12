"use client";

/** The trail in the top bar: section, then the record and the page inside
 *  it (Companies › Tata Consultancy Services › Financials). A Company's
 *  crumb shows its name once known, sharing the ["company", id] query the
 *  Company's own pages make, so it costs no extra request. A Schema's crumb
 *  does the same with the Schema workspace's query. */

import { useQuery } from "@tanstack/react-query";
import { usePathname } from "next/navigation";

import { Crumbs } from "@/components/ui/Crumbs";
import { getCompany, getSchemaSummary } from "@/lib/api/v1client";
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
  // Shares the Schema workspace's own ["extraction-schema", id] query.
  const schemaId = crumbs.find((c) => c.schemaId)?.schemaId;
  const schema = useQuery({
    queryKey: ["extraction-schema", schemaId],
    queryFn: () => getSchemaSummary(schemaId!),
    enabled: Boolean(schemaId),
  });
  return (
    <Crumbs
      items={crumbs.map((c) => ({
        label: c.companyId
          ? (company.data?.name ?? c.label)
          : c.schemaId
            ? (schema.data?.name ?? c.label)
            : c.label,
        href: c.href,
      }))}
    />
  );
}
