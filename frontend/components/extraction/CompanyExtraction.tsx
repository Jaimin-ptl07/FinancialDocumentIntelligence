"use client";

/** A Company's way into extraction (#87). The company-level Extraction page
 *  is gone: runs start, and results are reviewed, in the schema's
 *  Extraction tab. `CompanyExtractionLink` opens that tab narrowed to the
 *  Company; `ExtractionRedirect` sends the old address
 *  (`/companies/[id]/extraction`) there. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { listSchemas } from "@/lib/api/v1client";
import { companyExtractionHref } from "@/lib/extraction";
import { buttonClass } from "@/components/ui";

const useSchemas = () => useQuery({ queryKey: ["extraction-schemas"], queryFn: listSchemas });

export function CompanyExtractionLink({ companyId }: { companyId: string }) {
  const schemas = useSchemas();
  return (
    <Link href={companyExtractionHref(schemas.data?.schemas ?? [], companyId)} className={buttonClass("ghost", "sm")}>
      Extraction results
    </Link>
  );
}

export function ExtractionRedirect({ companyId }: { companyId: string }) {
  const schemas = useSchemas();
  const router = useRouter();
  const settled = schemas.isSuccess || schemas.isError;
  const href = companyExtractionHref(schemas.data?.schemas ?? [], companyId);
  useEffect(() => {
    if (settled) router.replace(href);
  }, [settled, href, router]);
  return (
    <p role="status" style={{ padding: "var(--sp-5) var(--sp-8)", fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
      Extraction moved to Schemas &amp; Extraction. Opening it…
    </p>
  );
}
