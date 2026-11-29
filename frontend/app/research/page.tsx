"use client";

import { useSearchParams } from "next/navigation";

import { ResearchChat } from "@/components/research/chat/ResearchChat";

/** A new research Conversation; `?company=` starts it scoped to that Company
 *  (the Company's Research tab links here). */
export default function Page() {
  const company = useSearchParams().get("company");
  return <ResearchChat conversationId={null} initialCompanyId={company} />;
}
