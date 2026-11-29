"use client";

import { redirect, useSearchParams } from "next/navigation";
import { use } from "react";

/** The Reports tab became the Company page's Filings (UX2, #83). An old link
 *  -- including the awaiting-confirmation `?confirm=` -- lands there. */
export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  const confirm = useSearchParams().get("confirm");
  redirect(`/companies/${companyId}${confirm ? `?confirm=${encodeURIComponent(confirm)}` : ""}`);
}
