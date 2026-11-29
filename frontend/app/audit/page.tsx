"use client";

/** Audit log (#82): the fourth section's place in the navigation. The log
 *  itself -- who did what across Research, Extraction, filings and schemas
 *  -- arrives with #88 (audit events backend) and #89 (this screen).
 *
 *  Until then, `?run=<id>` (where the retired /activity/<id> redirects)
 *  still opens that Agent run, so no old link dead-ends. */

import { useSearchParams } from "next/navigation";

import { RunDetail } from "@/components/activity/RunDetail";
import { PageHeader } from "@/components/shell/PageHeader";
import { EmptyState } from "@/components/ui/EmptyState";

export default function AuditPage() {
  const run = useSearchParams().get("run");
  if (run) return <RunDetail runId={run} />;
  return (
    <>
      <PageHeader
        eyebrow="Audit log"
        title="Audit log"
        lede="Who did what, and when: research, extraction runs, filings and schema changes."
      />
      <div style={{ padding: "var(--sp-6) var(--sp-8)", maxWidth: "64rem" }}>
        <EmptyState
          eyebrow="Coming in #89"
          title="Audit log — coming in #89"
          description="Every Research question, Extraction run, filing and schema change will be listed here with who made it and when."
        />
      </div>
    </>
  );
}
