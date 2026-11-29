"use client";

import { use } from "react";

import { ResearchChat } from "@/components/research/chat/ResearchChat";

export default function Page({ params }: { params: Promise<{ conversationId: string }> }) {
  const { conversationId } = use(params);
  return <ResearchChat conversationId={conversationId} />;
}
