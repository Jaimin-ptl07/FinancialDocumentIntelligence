"use client";

import { use } from "react";

import { FinancialHistory } from "@/components/companies/FinancialHistory";

export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  return <FinancialHistory companyId={companyId} />;
}
