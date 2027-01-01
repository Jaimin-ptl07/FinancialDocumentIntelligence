"use client";

/** One Batch (#229), for admins. */

import { use } from "react";

import { BatchDetail } from "@/components/processing/BatchDetail";
import { ProcessingGate } from "@/components/processing/ProcessingGate";

export default function BatchPage({ params }: { params: Promise<{ batchId: string }> }) {
  const batchId = decodeURIComponent(use(params).batchId);
  return (
    <ProcessingGate>
      <BatchDetail key={batchId} batchId={batchId} />
    </ProcessingGate>
  );
}
