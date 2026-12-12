"use client";

/** `/schemas/[id]` (#86): one schema's workspace. The header says whose it
 *  is and where it came from; Fork is the primary action on a schema the
 *  caller cannot edit (the FDI system schema, or someone else's).
 *
 *  The body is a tab set: Editor, Versions and Extraction (#87: run the
 *  schema, review and compare runs). Every panel stays mounted (hidden when
 *  not selected), so unsaved edits in the Editor survive a look at another
 *  tab -- keep that when adding a tab. The selected tab is in the address
 *  (`?tab=versions`, `?tab=extraction&company=<id>`), so a link can open
 *  one. */

import { useQuery } from "@tanstack/react-query";
import { GitFork, Lock } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { serverMessage } from "@/lib/extraction";
import type { ExtractionSchemaSummary } from "@/lib/api/schema";
import { getSchemaSummary } from "@/lib/api/v1client";
import { Button, ErrorState, PageTitle, Skeleton, SkeletonText, StatusPill, Tabs, type TabItem } from "@/components/ui";
import { SchemaEditor } from "./SchemaEditor";
import { ExtractionTab } from "./ExtractionTab";
import { ForkDialog, SchemaStatus, lineageLabel, ownerLabel } from "./SchemaList";
import { VersionsPanel } from "./VersionsPanel";

export type SchemaTab = "editor" | "versions" | "extraction";

/** The tabs of a schema, in order. */
export function schemaTabs(): (TabItem & { id: SchemaTab })[] {
  return [
    { id: "editor", label: "Editor" },
    { id: "versions", label: "Versions" },
    { id: "extraction", label: "Extraction" },
  ];
}

const isTab = (t: string | null | undefined): t is SchemaTab =>
  schemaTabs().some((x) => x.id === t);

export function SchemaWorkspace({ schemaId }: { schemaId: string }) {
  const summary = useQuery({ queryKey: ["extraction-schema", schemaId], queryFn: () => getSchemaSummary(schemaId) });
  const s = summary.data;
  const [forking, setForking] = useState(false);
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const requested = params?.get("tab");
  const tab: SchemaTab = isTab(requested) ? requested : "editor";
  const companyId = params?.get("company") ?? null;
  // The Extraction tab mounts on its first visit (it polls live runs), then
  // stays mounted like the others.
  const [visited, setVisited] = useState<ReadonlySet<SchemaTab>>(() => new Set([tab]));
  if (!visited.has(tab)) setVisited(new Set([...visited, tab]));
  const go = (change: (q: URLSearchParams) => void) => {
    const q = new URLSearchParams(params?.toString() ?? "");
    change(q);
    const search = q.toString();
    router.replace(`${pathname ?? `/schemas/${schemaId}`}${search ? `?${search}` : ""}`);
  };
  const select = (next: string) =>
    go((q) => {
      if (next === "editor") q.delete("tab");
      else q.set("tab", next);
    });

  const readOnly = s ? !s.owned_by_me : true;
  const description = s
    ? [s.owner_kind === "fdi" ? "System schema, read-only" : `Owner: ${ownerLabel(s)}`, lineageLabel(s)].filter(Boolean).join(". ")
    : undefined;

  return (
    <div className="flex flex-col gap-6 p-6 lg:p-8">
      <PageTitle
        title={
          s ? (
            <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span>{s.name}</span>
              <span className="flex items-center gap-2">
                {s.latest_version ? <StatusPill title="Latest published version">v{s.latest_version}</StatusPill> : null}
                <SchemaStatus schema={s} brief />
              </span>
            </span>
          ) : summary.isPending ? (
            <span aria-busy="true" className="block w-64">
              <span className="sr-only">Loading the schema</span>
              <Skeleton height="1.75rem" />
            </span>
          ) : (
            "Schema"
          )
        }
        description={description}
        actions={
          s ? (
            <Button
              variant={readOnly ? "primary" : "secondary"}
              disabled={!s.latest_version}
              onClick={() => setForking(true)}
              title={s.latest_version ? "Make a copy you can edit" : "Nothing published to fork yet"}
            >
              <GitFork aria-hidden="true" className="size-3.5" />
              Fork
            </Button>
          ) : null
        }
      />
      {summary.isError ? (
        <ErrorState title="This schema did not load" error={serverMessage(summary.error)} onRetry={() => void summary.refetch()} retrying={summary.isFetching} />
      ) : null}
      {!s ? (
        summary.isPending ? (
          <div className="rounded-lg border border-line bg-surface-1 p-4">
            <SkeletonText lines={6} />
          </div>
        ) : null
      ) : (
        <div className="flex min-w-0 flex-col gap-4">
          {readOnly ? (
            <p role="note" className="flex items-center gap-2 rounded-md border border-line bg-surface-2 px-3 py-2 text-sm text-fg-muted">
              <Lock aria-hidden="true" className="size-4 shrink-0 text-fg-subtle" />
              {s.owner_kind === "fdi"
                ? "FDI's standard schema is read-only. Fork it to make a copy you can edit and publish."
                : "Only its owner edits this schema. Fork it to make your own copy."}
            </p>
          ) : null}
          <Tabs label="Schema" items={schemaTabs()} value={tab} onChange={select} />
          {schemaTabs().map((t) => (
            <div key={t.id} role="tabpanel" aria-label={String(t.label)} hidden={t.id !== tab}>
              {t.id !== "extraction" || visited.has(t.id) ? (
                <SchemaTabPanel
                  tab={t.id}
                  schema={s}
                  onShowEditor={() => select("editor")}
                  companyId={companyId}
                  onClearCompany={() => go((q) => q.delete("company"))}
                />
              ) : null}
            </div>
          ))}
        </div>
      )}
      <ForkDialog source={forking ? s ?? null : null} onClose={() => setForking(false)} />
    </div>
  );
}

function SchemaTabPanel({ tab, schema, onShowEditor, companyId, onClearCompany }: {
  tab: SchemaTab; schema: ExtractionSchemaSummary; onShowEditor: () => void;
  companyId: string | null; onClearCompany: () => void;
}) {
  switch (tab) {
    case "editor":
      return <SchemaEditor schema={schema} />;
    case "versions":
      return <VersionsPanel schemaId={schema.id} editable={schema.owned_by_me} onRestored={onShowEditor} />;
    case "extraction":
      return <ExtractionTab schema={schema} companyId={companyId} onClearCompany={onClearCompany} />;
  }
}
