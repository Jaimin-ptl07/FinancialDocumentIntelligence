"use client";

import { use } from "react";

import { FogViewer, pageFromParam } from "@/components/fog/FogViewer";

/** A Report under its Company: the provenance viewer. `?page=N` opens it at
 *  that page. */
export default function Page({
  params,
  searchParams,
}: {
  params: Promise<{ companyId: string; docId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { docId } = use(params);
  const { page } = use(searchParams);
  return <FogViewer docId={docId} initialPage={pageFromParam(page)} />;
}
