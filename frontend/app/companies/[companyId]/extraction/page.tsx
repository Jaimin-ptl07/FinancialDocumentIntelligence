"use client";

import { use } from "react";

import { ExtractionWorkspace } from "@/components/extraction/ExtractionWorkspace";

export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  return <ExtractionWorkspace companyId={companyId} />;
}
