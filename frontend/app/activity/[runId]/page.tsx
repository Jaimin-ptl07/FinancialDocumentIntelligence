"use client";

import { use } from "react";

import { RunDetail } from "@/components/activity/RunDetail";

export default function Page({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = use(params);
  return <RunDetail runId={runId} />;
}
