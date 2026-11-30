"use client";

import { use } from "react";

import { ExtractionRedirect } from "@/components/extraction/CompanyExtraction";

/** The company-level Extraction page was removed (#87): extraction runs
 *  from the schema's Extraction tab. Old links land there, narrowed to the
 *  Company. */
export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  return <ExtractionRedirect companyId={companyId} />;
}
