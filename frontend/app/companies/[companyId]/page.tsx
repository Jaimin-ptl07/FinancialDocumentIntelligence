"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { use, useEffect } from "react";

import { CompanyOverview } from "@/components/companies/CompanyOverview";

/** A Company opens on its Overview (ADR-0028, plan decision 6). Its Reports
 *  used to live at this address: a link that asks to confirm one
 *  (`?confirm=<doc>`) is sent on to the Reports tab, query intact. */
export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  const router = useRouter();
  const confirm = useSearchParams().get("confirm");
  useEffect(() => {
    if (confirm) router.replace(`/companies/${companyId}/reports?confirm=${encodeURIComponent(confirm)}`);
  }, [confirm, companyId, router]);
  if (confirm) return null;
  return <CompanyOverview companyId={companyId} />;
}
