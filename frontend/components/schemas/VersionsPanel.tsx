"use client";

/** The Versions tab of `/schemas/[id]` (#86): every published version with
 *  its author, date and change note; view any one read-only; compare two
 *  (Fields added, removed and changed); and, for the owner, restore one
 *  into the draft. Versions never change -- restoring writes the draft. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useState } from "react";

import { serverMessage } from "@/lib/extraction";
import type { SchemaVersionSummary } from "@/lib/api/schema";
import {
  getDraft,
  getSchemaVersion,
  getSchemaVersionDiff,
  listSchemaVersions,
  restoreVersion,
} from "@/lib/api/v1client";
import { Button, type DataColumn, DataTable, Dialog, EmptyState, ErrorState, Select, SkeletonText, StatusPill } from "@/components/ui";
import { cn } from "@/components/ui/cn";
import { FieldWorkbench, draftKey } from "./SchemaEditor";
import { When } from "./SchemaList";

export function VersionsPanel({ schemaId, editable, onRestored }: {
  schemaId: string;
  editable: boolean;
  /** After a restore: the caller shows the draft (the Editor tab). */
  onRestored?: (version: number) => void;
}) {
  const queryClient = useQueryClient();
  const versions = useQuery({ queryKey: ["schema-versions", schemaId], queryFn: () => listSchemaVersions(schemaId) });
  const draft = useQuery({ queryKey: draftKey(schemaId), queryFn: () => getDraft(schemaId), enabled: editable });
  const [viewing, setViewing] = useState<number | null>(null);
  const [restoring, setRestoring] = useState<number | null>(null);
  const [restored, setRestored] = useState<number | null>(null);
  const list = versions.data?.versions ?? [];

  const restore = useMutation({
    mutationFn: (v: number) => restoreVersion(schemaId, v, draft.data?.revision ?? 0),
    onSuccess: (d, v) => {
      queryClient.setQueryData(draftKey(schemaId), d);
      void queryClient.invalidateQueries({ queryKey: ["extraction-schemas"] });
      void queryClient.invalidateQueries({ queryKey: ["extraction-schema", schemaId] });
      setRestoring(null);
      setRestored(v);
      onRestored?.(v);
    },
  });

  if (versions.isError) {
    return <ErrorState title="Versions did not load" error={serverMessage(versions.error)} onRetry={() => void versions.refetch()} retrying={versions.isFetching} />;
  }
  if (versions.isPending) {
    return (
      <div aria-busy="true" className="rounded-lg border border-line bg-surface-1 p-4">
        <span className="sr-only">Loading the versions</span>
        <SkeletonText lines={4} />
      </div>
    );
  }
  if (list.length === 0) {
    return <EmptyState title="No versions yet" description="Publish the draft to make its first version." />;
  }

  const columns: DataColumn<SchemaVersionSummary>[] = [
    {
      key: "version", header: "Version", pinned: true, sortValue: (v) => v.version,
      cell: (v) => (
        <span className="flex items-center gap-2">
          <span className="tabular font-medium text-fg">v{v.version}</span>
          {v.version === list[0]?.version ? <StatusPill tone="positive">Latest</StatusPill> : null}
        </span>
      ),
    },
    { key: "published", header: "Published", sortValue: (v) => new Date(v.published_at), cell: (v) => <When iso={v.published_at} /> },
    {
      key: "author", header: "Author",
      cell: (v) => <span className="text-fg-muted">{v.published_by_email ?? (v.published_by ? "An Invitee" : "FDI")}</span>,
    },
    { key: "note", header: "Change note", cell: (v) => v.notes || <span className="text-fg-subtle">—</span> },
    { key: "fields", header: "Fields", numeric: true, sortValue: (v) => v.field_count, cell: (v) => v.field_count },
  ];

  return (
    <div className="flex flex-col gap-5">
      {restored !== null ? (
        <p role="status" className="rounded-md border border-line bg-surface-2 px-3 py-2 text-sm text-fg">
          Restored v{restored} into the draft. Review it in the Editor, then publish.
        </p>
      ) : null}
      <DataTable caption="Published versions" columns={columns} rows={list} rowKey={(v) => String(v.version)}
        rowLabel={(v) => `v${v.version}`}
        selectedKey={viewing !== null ? String(viewing) : null} onRowOpen={(v) => setViewing(v.version)}
        rowActions={(v) => (
          <>
            <Button size="sm" aria-label={`View v${v.version}`} onClick={() => setViewing(v.version)}>View</Button>
            {editable ? (
              <Button size="sm" aria-label={`Restore v${v.version}`} onClick={() => setRestoring(v.version)}>Restore</Button>
            ) : null}
          </>
        )} />
      {viewing !== null ? <VersionView schemaId={schemaId} version={viewing} onClose={() => setViewing(null)} /> : null}
      <CompareVersions schemaId={schemaId} versions={list.map((v) => v.version)} />
      <Dialog open={restoring !== null} onClose={() => setRestoring(null)} title={`Restore v${restoring ?? ""} into the draft?`}
        description="The draft becomes this version. Unsaved edits and unpublished changes are replaced; published versions stay as they are."
        footer={
          <>
            <Button onClick={() => setRestoring(null)}>Cancel</Button>
            <Button variant="primary" busy={restore.isPending} busyLabel="Restoring"
              onClick={() => restoring !== null && restore.mutate(restoring)}>
              Restore v{restoring ?? ""}
            </Button>
          </>
        }>
        {restore.isError ? <ErrorState compact title="The version was not restored" error={serverMessage(restore.error)} /> : null}
      </Dialog>
    </div>
  );
}

function CompareVersions({ schemaId, versions }: { schemaId: string; versions: number[] }) {
  const newest = versions[0];
  const [from, setFrom] = useState(String(versions[1] ?? newest));
  const [to, setTo] = useState(String(newest));
  const [asked, setAsked] = useState<[number, number] | null>(null);
  const diff = useQuery({
    queryKey: ["schema-diff", schemaId, asked],
    queryFn: () => getSchemaVersionDiff(schemaId, asked![1], asked![0]),
    enabled: asked !== null,
  });
  const options = versions.map((v) => ({ value: String(v), label: `v${v}` }));
  if (versions.length < 2) return null;

  const d = diff.data;
  return (
    <section aria-label="Compare versions" className="rounded-lg border border-line bg-surface-1 p-4">
      <h3 className="text-base font-semibold text-fg">Compare versions</h3>
      <form className="mt-3 flex flex-wrap items-end gap-3"
        onSubmit={(e) => { e.preventDefault(); setAsked([Number(from), Number(to)]); }}>
        <Select label="From" value={from} onChange={(e) => setFrom(e.target.value)} options={options} />
        <Select label="To" value={to} onChange={(e) => setTo(e.target.value)} options={options} />
        <Button type="submit" disabled={from === to} busy={diff.isFetching} busyLabel="Comparing">Compare</Button>
      </form>
      {diff.isError ? <ErrorState compact className="mt-3" title="The comparison did not load" error={serverMessage(diff.error)} onRetry={() => void diff.refetch()} /> : null}
      {d ? (
        <div aria-label={`Changes from v${d.from_version} to v${d.to_version}`} role="region" className="mt-4 flex flex-col gap-3 text-sm">
          {d.added.length + d.removed.length + d.changed.length === 0 ? (
            <p className="text-fg-muted">No Field changed between v{d.from_version} and v{d.to_version}.</p>
          ) : null}
          <DiffList title="Added" kind="added" items={d.added.map((f) => ({ id: f.field_id, text: f.name }))} />
          <DiffList title="Removed" kind="removed" items={d.removed.map((f) => ({ id: f.field_id, text: f.name }))} />
          <DiffList title="Changed" kind="changed"
            items={d.changed.map((c) => ({ id: c.field_id, text: `${c.name} — ${c.changed.join(", ")}` }))} />
        </div>
      ) : null}
    </section>
  );
}

const DIFF = {
  added: { mark: "+", row: "bg-positive-subtle", sign: "text-positive" },
  removed: { mark: "−", row: "bg-negative-subtle", sign: "text-negative" },
  changed: { mark: "~", row: "bg-surface-2", sign: "text-fg-muted" },
} as const;

/** One kind of change as signed lines: the sign says what happened, the
 *  wash repeats it. */
function DiffList({ title, items, kind }: { title: string; items: { id: string; text: string }[]; kind: keyof typeof DIFF }) {
  if (items.length === 0) return null;
  const look = DIFF[kind];
  return (
    <div>
      <h4 className="mb-1 text-xs font-medium text-fg-muted">{title} ({items.length})</h4>
      <ul aria-label={title} className="overflow-hidden rounded-md border border-line">
        {items.map((i) => (
          <li key={i.id} className={cn("flex gap-2 border-b border-line px-3 py-1 last:border-b-0", look.row)}>
            <span aria-hidden="true" className={cn("w-3 shrink-0 text-center font-mono font-semibold", look.sign)}>{look.mark}</span>
            <span className={cn("min-w-0 text-fg", kind === "removed" && "line-through")}>{i.text}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function VersionView({ schemaId, version, onClose }: { schemaId: string; version: number; onClose: () => void }) {
  const v = useQuery({ queryKey: ["schema-version", schemaId, version], queryFn: () => getSchemaVersion(schemaId, version) });
  return (
    <section aria-label={`Version ${version}, read-only`} className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 text-base font-semibold text-fg">
          Version {version}
          <StatusPill>Read-only</StatusPill>
        </h3>
        <Button size="sm" variant="ghost" onClick={onClose}>
          <X aria-hidden="true" className="size-3.5" />
          Close
        </Button>
      </div>
      {v.isError ? <ErrorState title={`Version ${version} did not load`} error={serverMessage(v.error)} onRetry={() => void v.refetch()} /> : null}
      {v.data ? (
        <FieldWorkbench key={version} fields={v.data.fields} groups={v.data.groups} readOnly />
      ) : v.isPending ? (
        <div aria-busy="true" className="rounded-lg border border-line bg-surface-1 p-4"><SkeletonText lines={5} /></div>
      ) : null}
    </section>
  );
}
