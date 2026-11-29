"use client";

import { use } from "react";

import { CompanyReports } from "@/components/companies/CompanyReports";

export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  return <CompanyReports companyId={companyId} />;
}
