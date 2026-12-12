"use client";

import { use } from "react";

import { CompanyActivity } from "@/components/companies/CompanyActivity";

/** The Activity tab: what happened to this Company's data. */
export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  return <CompanyActivity companyId={companyId} />;
}
