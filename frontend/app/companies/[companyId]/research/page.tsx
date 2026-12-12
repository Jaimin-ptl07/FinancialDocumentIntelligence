"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { use, useEffect } from "react";

import { CompanyResearch } from "@/components/companies/CompanyResearch";

/** A Company's Research tab: only the Conversations whose scope includes it,
 *  each opening in Research (UX3, #84). An old `?conversation=` link
 *  forwards to the Conversation's own address. */
export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  const router = useRouter();
  const legacy = useSearchParams().get("conversation");
  useEffect(() => {
    if (legacy) router.replace(`/research/${encodeURIComponent(legacy)}`);
  }, [legacy, router]);
  return <CompanyResearch companyId={companyId} />;
}
