"use client";

import { use } from "react";

import { CompanyFilings } from "@/components/companies/CompanyFilings";

/** A Company opens on its Filings (UX2, #83). */
export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  return <CompanyFilings companyId={companyId} />;
}
