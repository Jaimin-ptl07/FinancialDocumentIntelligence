"use client";

import { use } from "react";

import { CompanyFilings } from "@/components/companies/CompanyFilings";

/** The Reports tab: the Company's Reports by Fiscal year. `?confirm=<doc>`
 *  opens that Report's confirmation. */
export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  return <CompanyFilings companyId={companyId} />;
}
