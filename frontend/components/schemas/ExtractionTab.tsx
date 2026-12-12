"use client";

/** The schema's Extraction tab (#87, ADR-0023): run this schema -- a
 *  published version, or the draft as a dry run -- over chosen filings,
 *  watch its runs, review the values a run found, compare two runs to judge
 *  a schema edit by its effect, and export a run. Edit a Field in the Editor
 *  tab, run the draft here, compare, publish, run again: all without leaving
 *  the schema.
 *
 *  `?company=` (the link from a Company page) preselects that Company in the
 *  run panel and narrows the results grid to its filings. */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import type { ExtractionSchemaSummary } from "@/lib/api/schema";
import { getCompany } from "@/lib/api/v1client";
import { CompareRuns } from "@/components/extraction/CompareRuns";
import { RunPanel } from "@/components/extraction/RunPanel";
import { RunResults } from "@/components/extraction/RunResults";
import { RunsList, runsKey, useSchemaRuns } from "@/components/extraction/RunsList";
import { Plus, X } from "lucide-react";

import { Button } from "@/components/ui";

export function ExtractionTab({
  schema,
  companyId,
  onClearCompany,
}: {
  schema: ExtractionSchemaSummary;
  companyId?: string | null;
  onClearCompany?: () => void;
}) {
  const queryClient = useQueryClient();
  const runs = useSchemaRuns(schema.id);
  const [selected, setSelected] = useState<string | null>(null);
  const [launching, setLaunching] = useState(false);
  const company = useQuery({
    queryKey: ["company", companyId],
    queryFn: () => getCompany(companyId!),
    enabled: Boolean(companyId),
  });
  const list = runs.data?.runs ?? [];
  const current = list.find((r) => r.id === selected) ?? list[0] ?? null;
  const nothingToRun = schema.latest_version === null && !schema.owned_by_me;

  return (
    <div className="flex min-w-0 flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-prose text-sm text-fg-muted">
          Run this schema over filings, review what it found, and compare runs to see what a schema edit changed.
        </p>
        <Button variant={launching ? "secondary" : "primary"} aria-expanded={launching} disabled={nothingToRun}
          title={nothingToRun ? "Nothing published to run yet" : undefined} onClick={() => setLaunching(!launching)}>
          {launching ? <X aria-hidden="true" className="size-4" /> : <Plus aria-hidden="true" className="size-4" />}
          {launching ? "Close" : "New run"}
        </Button>
      </div>
      {launching ? (
        <RunPanel schema={schema} companyId={companyId}
          onStarted={(runId) => {
            setSelected(runId);
            setLaunching(false);
            void queryClient.invalidateQueries({ queryKey: runsKey(schema.id) });
            void queryClient.invalidateQueries({ queryKey: ["extraction-schema", schema.id] });
          }} />
      ) : null}
      <RunsList schemaId={schema.id} selected={current?.id ?? null} onSelect={setSelected}
        onNewRun={nothingToRun || launching ? undefined : () => setLaunching(true)} />
      {current ? (
        <RunResults run={current} companyId={companyId} companyName={company.data?.name ?? null}
          onShowAllCompanies={onClearCompany} />
      ) : null}
      {list.length ? <CompareRuns runs={list} selected={current?.id ?? null} /> : null}
    </div>
  );
}
