"use client";

import { use } from "react";

import { ResearchSessionView } from "@/components/research/ResearchSessionView";

export default function Page({ params }: { params: Promise<{ sessionId: string }> }) {
  const { sessionId } = use(params);
  return <ResearchSessionView sessionId={sessionId} />;
}
