"use client";

import { use } from "react";

import { CompanyShell } from "@/components/companies/CompanyShell";

export default function CompanyLayout({
  params,
  children,
}: {
  params: Promise<{ companyId: string }>;
  children: React.ReactNode;
}) {
  const { companyId } = use(params);
  return <CompanyShell companyId={companyId}>{children}</CompanyShell>;
}
