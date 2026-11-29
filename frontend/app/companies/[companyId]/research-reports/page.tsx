"use client";

import { use } from "react";

import { ResearchReports } from "@/components/reports/ResearchReports";

export default function Page({ params }: { params: Promise<{ companyId: string }> }) {
  const { companyId } = use(params);
  return <ResearchReports companyId={companyId} />;
}
