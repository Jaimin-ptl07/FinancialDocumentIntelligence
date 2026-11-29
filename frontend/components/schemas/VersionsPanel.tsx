"use client";

/** The Versions tab of `/schemas/[id]` (#86): every published version with
 *  its author, date and change note; view any one read-only; compare two
 *  (Fields added, removed and changed); and, for the owner, restore one
 *  into the draft. Versions never change -- restoring writes the draft. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import type { SchemaVersionSummary } from "@/lib/api/schema";
import {
  getDraft,
  getSchemaVersion,
  getSchemaVersionDiff,
  listSchemaVersions,
  restoreVersion,
} from "@/lib/api/v1client";
import { Button, Dialog, EmptyState, Select, Skeleton, Table, type Column } from "@/components/ui";
import { FieldWorkbench, draftKey } from "./SchemaEditor";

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

  if (versions.isError) return <p role="alert">{(versions.error as Error).message}</p>;
  if (versions.isPending) return <Skeleton height="8rem" />;
  if (list.length === 0) {
    return <EmptyState title="No versions yet" description="Publish the draft to make its first version." />;
  }

  const columns: Column<SchemaVersionSummary>[] = [
    { key: "version", header: "Version", sortValue: (v) => v.version, cell: (v) => <span className="data">v{v.version}</span> },
    { key: "published", header: "Published", sortValue: (v) => v.published_at, cell: (v) => new Date(v.published_at).toLocaleString() },
    { key: "author", header: "Author", cell: (v) => v.published_by_email ?? (v.published_by ? "An Invitee" : "FDI") },
    { key: "note", header: "Change note", cell: (v) => v.notes || <span style={{ color: "var(--ink-faint)" }}>—</span> },
    { key: "fields", header: "Fields", numeric: true, cell: (v) => String(v.field_count) },
    {
      key: "actions", header: <span className="sr-only">Actions</span>,
      cell: (v) => (
        <div className="flex" style={{ gap: "var(--sp-1)" }}>
          <Button size="sm" aria-label={`View v${v.version}`} onClick={() => setViewing(v.version)}>View</Button>
          {editable ? (
            <Button size="sm" aria-label={`Restore v${v.version}`} onClick={() => setRestoring(v.version)}>Restore</Button>
          ) : null}
        </div>
      ),
    },
  ];

  return (
    <div style={{ display: "grid", gap: "var(--sp-5)" }}>
      {restored !== null ? (
        <p role="status" style={{ fontSize: "var(--text-sm)" }}>
          Restored v{restored} into the draft. Review it in the Editor, then publish.
        </p>
      ) : null}
      <Table caption="Published versions" columns={columns} rows={list} rowKey={(v) => String(v.version)} />
      <CompareVersions schemaId={schemaId} versions={list.map((v) => v.version)} />
      {viewing !== null ? <VersionView schemaId={schemaId} version={viewing} onClose={() => setViewing(null)} /> : null}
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
        {restore.isError ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{(restore.error as Error).message}</p> : null}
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

  return (
    <section aria-label="Compare versions" className="sheet-flat" style={{ padding: "var(--sp-4)" }}>
      <h3 className="eyebrow">Compare versions</h3>
      <form className="flex items-end" style={{ gap: "var(--sp-3)", marginTop: "var(--sp-2)", flexWrap: "wrap" }}
        onSubmit={(e) => { e.preventDefault(); setAsked([Number(from), Number(to)]); }}>
        <Select label="From" value={from} onChange={(e) => setFrom(e.target.value)} options={options} />
        <Select label="To" value={to} onChange={(e) => setTo(e.target.value)} options={options} />
        <Button type="submit" disabled={from === to}>Compare</Button>
      </form>
      {diff.isError ? <p role="alert">{(diff.error as Error).message}</p> : null}
      {diff.data ? (
        <div aria-label={`Changes from v${diff.data.from_version} to v${diff.data.to_version}`} role="region"
          style={{ marginTop: "var(--sp-3)", fontSize: "var(--text-sm)", display: "grid", gap: "var(--sp-2)" }}>
          {diff.data.added.length + diff.data.removed.length + diff.data.changed.length === 0 ? (
            <p>No Field changed between v{diff.data.from_version} and v{diff.data.to_version}.</p>
          ) : null}
          <DiffList title="Added" items={diff.data.added.map((f) => ({ id: f.field_id, text: f.name }))} mark="+" />
          <DiffList title="Removed" items={diff.data.removed.map((f) => ({ id: f.field_id, text: f.name }))} mark="−" struck />
          <DiffList title="Changed" mark="~"
            items={diff.data.changed.map((c) => ({ id: c.field_id, text: `${c.name} — ${c.changed.join(", ")}` }))} />
        </div>
      ) : null}
    </section>
  );
}

function DiffList({ title, items, mark, struck = false }: {
  title: string; items: { id: string; text: string }[]; mark: string; struck?: boolean;
}) {
  if (items.length === 0) return null;
  return (
    <div>
      <h4 style={{ fontWeight: 600 }}>{title} ({items.length})</h4>
      <ul aria-label={title}>
        {items.map((i) => (
          <li key={i.id} style={{ textDecoration: struck ? "line-through" : undefined }}>
            <span className="data" aria-hidden="true">{mark} </span>{i.text}
          </li>
        ))}
      </ul>
    </div>
  );
}

function VersionView({ schemaId, version, onClose }: { schemaId: string; version: number; onClose: () => void }) {
  const v = useQuery({ queryKey: ["schema-version", schemaId, version], queryFn: () => getSchemaVersion(schemaId, version) });
  return (
    <section aria-label={`Version ${version}, read-only`}>
      <div className="flex items-center justify-between" style={{ marginBottom: "var(--sp-2)" }}>
        <h3 className="eyebrow">v{version} · read-only</h3>
        <Button size="sm" variant="ghost" onClick={onClose}>Close</Button>
      </div>
      {v.isError ? <p role="alert">{(v.error as Error).message}</p> : null}
      {v.data ? <FieldWorkbench key={version} fields={v.data.fields} groups={v.data.groups} readOnly /> : <Skeleton height="8rem" />}
    </section>
  );
}
