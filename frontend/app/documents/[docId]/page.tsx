"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { use, useEffect } from "react";

import { getReport } from "@/lib/api/v1client";
import { FogViewer } from "@/components/fog/FogViewer";
import { Skeleton } from "@/components/ui/Skeleton";

/** The route shell. A Report filed under its Company has its home there now
 *  (S9, #38): an old bookmark redirects to it. One that is not filed -- or
 *  whose registry entry cannot be read -- stays usable here. The screen
 *  itself takes a plain `docId` so it can be rendered, and tested, without
 *  a route. */
export default function ReportViewerPage({ params }: { params: Promise<{ docId: string }> }) {
  const { docId } = use(params);
  const router = useRouter();
  const report = useQuery({ queryKey: ["report", docId], queryFn: () => getReport(docId), retry: false });
  const home =
    report.data?.company_id && report.data.link_status !== "awaiting_confirmation"
      ? `/companies/${report.data.company_id}/reports/${docId}`
      : null;

  useEffect(() => {
    if (home) router.replace(home);
  }, [home, router]);

  if (report.isPending || home) {
    return (
      <div aria-busy="true" className="flex flex-col gap-4 p-6 lg:p-8">
        <span className="sr-only">Opening the report</span>
        <Skeleton width="18rem" height="1.5rem" />
        <Skeleton height="60vh" />
      </div>
    );
  }
  return <FogViewer docId={docId} />;
}
