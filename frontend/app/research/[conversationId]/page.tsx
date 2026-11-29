"use client";

import { use } from "react";

import { ResearchWorkspace } from "@/components/research/ResearchWorkspace";

export default function Page({ params }: { params: Promise<{ conversationId: string }> }) {
  const { conversationId } = use(params);
  return <ResearchWorkspace conversationId={conversationId} />;
}
