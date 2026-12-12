"use client";

/** Fetches the three FOG artifacts, picks a basis, and composes the panels
 *  beside the source PDF.
 *
 *  Three INDEPENDENT queries -- one per artifact -- so one failing stage does
 *  not blank the page: `lib/fog.ts`'s readers are total and degrade a
 *  missing or malformed body to an empty result on their own, so a stage that
 *  has not run yet only removes what depended on it, never the rest of the
 *  screen. A stage that failed to fetch (as opposed to one that returned
 *  something malformed) gets its own "not built yet" notice naming the stage
 *  -- a filing mid-ingest is the normal case, not an error.
 *
 *  `PdfCanvas` always gets `regions={null}`: a FOG line item carries its
 *  ADDRESS (page, table_index, source_row), not its geometry. Resolving
 *  `structure.tables[i].grid.cell_regions[row]` here would be a second
 *  implementation of `documents/domain/provenance.py` in TypeScript (spec §4) -- two
 *  representations of one rule drifting apart is the shape of the RITES
 *  note-grammar bug, where all 10 references silently resolved to nothing. */

import { ChevronLeft, ChevronRight } from "lucide-react";
import { useCallback, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { getArtifact, getDocument, pdfUrl } from "@/lib/api";
import { filingLabel } from "@/lib/documents";
import { IconButton } from "@/components/ui/Button";
import { StatusPill } from "@/components/ui/StatusPill";
import { Tabs } from "@/components/ui/Tabs";
import { PdfCanvas } from "@/components/viewer/PdfCanvas";
import { FactsPanel } from "@/components/fog/FactsPanel";
import { AttentionPanel } from "@/components/fog/AttentionPanel";
import { HealthPanel } from "@/components/fog/HealthPanel";
import {
  chooseBasis,
  readContested,
  readFacts,
  readHealth,
  readUnmapped,
  type FogFact,
  type Health,
} from "@/lib/fog";

const EMPTY_HEALTH: Health = {
  footing: [],
  checks: [],
  coverage: {},
  mapping: {},
  schemaUsable: null,
};

const STAGES = ["fog_objects", "fog_mapping", "fog_reason"] as const;

/** `?page=N` in the address opens the Report at that page (an Evidence pane's
 *  "Open report" link uses it); anything else starts at page 1. */
export function pageFromParam(value: string | string[] | undefined): number {
  const n = Number(Array.isArray(value) ? value[0] : value);
  return Number.isInteger(n) && n >= 1 ? n : 1;
}

export function FogViewer({ docId, initialPage = 1 }: { docId: string; initialPage?: number }) {
  const [selectedTag, setSelectedTag] = useState<string | null>(null);
  const [page, setPage] = useState(initialPage);
  const [pageCount, setPageCount] = useState<number | null>(null);
  const [tab, setTab] = useState("facts");

  const { data: doc } = useQuery({
    queryKey: ["document", docId],
    queryFn: () => getDocument(docId),
  });

  // One useQuery per artifact -- NOT a single combined fetch -- so a stage
  // that has not run yet does not take the other two down with it.
  const fogQuery = useQuery({
    queryKey: ["artifact", docId, "fog_objects"],
    queryFn: () => getArtifact(docId, "fog_objects"),
  });
  const mappingQuery = useQuery({
    queryKey: ["artifact", docId, "fog_mapping"],
    queryFn: () => getArtifact(docId, "fog_mapping"),
  });
  const reasonQuery = useQuery({
    queryKey: ["artifact", docId, "fog_reason"],
    queryFn: () => getArtifact(docId, "fog_reason"),
  });

  const queriesByStage = {
    fog_objects: fogQuery,
    fog_mapping: mappingQuery,
    fog_reason: reasonQuery,
  } as const;
  const missingStages = STAGES.filter((stage) => queriesByStage[stage].isError);

  // `chooseBasis` and every reader below are TOTAL -- they take `unknown`
  // and degrade a missing or errored query's `undefined` data to an empty
  // view model rather than throwing, so a stage that failed to fetch just
  // means less to show, never a blank screen.
  const basis = chooseBasis(reasonQuery.data);
  const facts = basis
    ? readFacts(reasonQuery.data, mappingQuery.data, fogQuery.data, basis)
    : [];
  const contested = basis ? readContested(reasonQuery.data, basis) : [];
  const unmapped = basis ? readUnmapped(mappingQuery.data, basis) : [];
  const health = basis
    ? readHealth(reasonQuery.data, mappingQuery.data, fogQuery.data, basis)
    : EMPTY_HEALTH;

  // Selecting a fact is what turns the page -- a `LineItem`'s address names
  // a page, never a region, so this is the only navigation a fact can drive.
  const select = useCallback((fact: FogFact) => {
    setSelectedTag(fact.tag);
    if (fact.page !== null) setPage(fact.page);
  }, []);

  const onPageCount = useCallback((count: number) => setPageCount(count), []);

  const tabs = [
    { id: "facts", label: `Facts ${facts.length}` },
    { id: "attention", label: `Needs attention ${contested.length + unmapped.length}` },
    { id: "health", label: "Health" },
  ];
  const tabLabel = tabs.find((t) => t.id === tab)?.label ?? "";

  return (
    <div className="flex h-[calc(100dvh-var(--chrome-h))] min-h-0 flex-col">
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-line bg-surface-1 px-4 py-2 lg:px-6">
        <div className="flex min-w-0 items-center gap-3">
          <h1 className="truncate text-base font-semibold text-fg">{filingLabel(doc)}</h1>
          {basis ? (
            <StatusPill tone="neutral">{basis.charAt(0).toUpperCase() + basis.slice(1)}</StatusPill>
          ) : (
            <StatusPill tone="warning">No basis in this report</StatusPill>
          )}
        </div>
        <div role="group" aria-label="Pages" className="flex items-center gap-1">
          <IconButton size="sm" label="Previous page" disabled={page <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>
            <ChevronLeft aria-hidden="true" className="size-4" />
          </IconButton>
          <span aria-live="polite" className="tabular px-1 text-sm text-fg-muted">
            Page {page}
            {pageCount ? ` of ${pageCount}` : ""}
          </span>
          <IconButton
            size="sm"
            label="Next page"
            disabled={pageCount !== null && page >= pageCount}
            onClick={() => setPage((p) => p + 1)}
          >
            <ChevronRight aria-hidden="true" className="size-4" />
          </IconButton>
        </div>
      </header>

      {missingStages.length > 0 ? (
        <div role="status" className="shrink-0 border-b border-warning-line bg-warning-subtle px-4 py-2 text-sm text-fg lg:px-6">
          {missingStages.map((stage) => (
            <p key={stage}>
              The step <span className="font-mono text-xs">{stage}</span> has not run for this report yet, so what
              depends on it is not built.
            </p>
          ))}
        </div>
      ) : null}

      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <div role="region" aria-label="Report page" tabIndex={0} className="focus-ring min-h-0 min-w-0 flex-1 overflow-auto bg-canvas p-4 lg:p-6">
          {/* PdfCanvas fits the page to its parent's width; this wrapper keeps
              the pane's padding out of that measurement. */}
          <div className="min-w-0">
            <PdfCanvas url={pdfUrl(docId)} page={page} regions={null} onPageCount={onPageCount} />
          </div>
        </div>

        <aside
          aria-label="What was read from this report"
          className="flex min-h-0 w-full flex-1 flex-col border-t border-line bg-surface-1 lg:w-(--drawer-w) lg:flex-none lg:border-l lg:border-t-0"
        >
          <div className="shrink-0 px-2">
            <Tabs label="Report details" items={tabs} value={tab} onChange={setTab} />
          </div>
          <div role="region" aria-label={tabLabel} className="min-h-0 flex-1 overflow-y-auto">
            {tab === "facts" ? <FactsPanel facts={facts} selected={selectedTag} onSelect={select} /> : null}
            {tab === "attention" ? <AttentionPanel contested={contested} unmapped={unmapped} /> : null}
            {tab === "health" ? <HealthPanel health={health} /> : null}
          </div>
        </aside>
      </div>
    </div>
  );
}
