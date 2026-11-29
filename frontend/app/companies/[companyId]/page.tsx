"use client";

import { use } from "react";

import { CompanyOverview } from "@/components/companies/CompanyOverview";

export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  return <CompanyOverview companyId={companyId} />;
}
