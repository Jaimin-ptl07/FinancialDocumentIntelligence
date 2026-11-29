"use client";

import { useSearchParams } from "next/navigation";
import { use } from "react";

import { ResearchWorkspace } from "@/components/research/ResearchWorkspace";

export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  const conversationId = useSearchParams().get("conversation");
  return <ResearchWorkspace companyId={companyId} conversationId={conversationId} />;
}
