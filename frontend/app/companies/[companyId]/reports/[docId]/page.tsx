"use client";

import { use } from "react";

import { FogViewer } from "@/components/fog/FogViewer";

/** A Report under its Company: the provenance viewer, unchanged. */
export default function Page({ params }: { params: Promise<{ companyId: string; docId: string }> }) {
  const { docId } = use(params);
  return <FogViewer docId={docId} />;
}
