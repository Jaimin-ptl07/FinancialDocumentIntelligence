"use client";

/** `/schemas` (#86): every Extraction schema in one table -- FDI's system
 *  schemas first -- with its owner, latest version, draft status, Field
 *  count and the caller's last run. **New schema** starts an empty one;
 *  **Fork** copies a published version with lineage. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import type { ExtractionSchemaSummary } from "@/lib/api/schema";
import { createSchema, forkSchema, listSchemas } from "@/lib/api/v1client";
import { draftLabel } from "@/lib/schemaDraft";
import { PageHeader } from "@/components/shell/PageHeader";
import { Badge, Button, Dialog, Input, Select, Table, type Column } from "@/components/ui";

const when = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleDateString() : "—");

export function ownerLabel(s: ExtractionSchemaSummary): string {
  if (s.owner_kind === "fdi") return "FDI";
  if (s.owner_kind === "me") return "Me";
  return s.owner_email ?? "Another Invitee";
}

export function lineageLabel(s: Pick<ExtractionSchemaSummary, "forked_from">): string | null {
  const f = s.forked_from;
  if (!f) return null;
  return `Forked from ${f.name ?? "a deleted schema"}${f.version ? ` v${f.version}` : ""}`;
}

export function SchemaList() {
  const schemas = useQuery({ queryKey: ["extraction-schemas"], queryFn: listSchemas });
  const [creating, setCreating] = useState(false);
  const [forking, setForking] = useState<ExtractionSchemaSummary | null>(null);
  const list = schemas.data?.schemas ?? [];

  const columns: Column<ExtractionSchemaSummary>[] = [
    {
      key: "name", header: "Schema", sortValue: (s) => s.name,
      cell: (s) => (
        <div>
          <Link href={`/schemas/${s.id}`} style={{ fontWeight: 600 }}>{s.name}</Link>{" "}
          {s.owner_kind === "fdi" ? <Badge title="Read-only; fork it to edit">System</Badge> : null}
          {lineageLabel(s) ? (
            <span style={{ display: "block", fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>{lineageLabel(s)}</span>
          ) : null}
        </div>
      ),
    },
    { key: "owner", header: "Owner", sortValue: ownerLabel, cell: ownerLabel },
    {
      key: "version", header: "Latest", sortValue: (s) => s.latest_version,
      cell: (s) => <span className="data">{s.latest_version ? `v${s.latest_version}` : "—"}</span>,
    },
    {
      key: "draft", header: "Draft",
      cell: (s) => (s.owner_kind === "me"
        ? draftLabel(s.draft.change_count, s.draft.base_version, s.draft.unpublished)
        : "—"),
    },
    {
      key: "fields", header: "Fields", numeric: true,
      sortValue: (s) => (s.latest_version ? s.field_count : s.draft.field_count),
      cell: (s) => String(s.latest_version ? s.field_count : s.draft.field_count),
    },
    { key: "run", header: "Last run", sortValue: (s) => s.last_run_at, cell: (s) => when(s.last_run_at) },
    {
      key: "actions", header: <span className="sr-only">Actions</span>,
      cell: (s) => (
        <Button size="sm" disabled={!s.latest_version} aria-label={`Fork ${s.name}`}
          title={s.latest_version ? undefined : "Nothing published to fork yet"}
          onClick={() => setForking(s)}>
          Fork
        </Button>
      ),
    },
  ];

  return (
    <>
      <PageHeader eyebrow="Schemas & Extraction" title="Schemas & Extraction"
        lede="The Fields FDI reads from every Report. Start from FDI's standard schema by forking it, or build your own.">
        <Button variant="primary" onClick={() => setCreating(true)}>New schema</Button>
      </PageHeader>
      <div style={{ padding: "var(--sp-6) var(--sp-8)", maxWidth: "80rem" }}>
        {schemas.isError ? <p role="alert">{(schemas.error as Error).message}</p> : null}
        <Table caption="Extraction schemas" columns={columns} rows={list} rowKey={(s) => s.id}
          loading={schemas.isPending} empty="No schemas yet." />
      </div>
      <NewSchemaDialog open={creating} onClose={() => setCreating(false)} />
      <ForkDialog source={forking} onClose={() => setForking(null)} />
    </>
  );
}

function NewSchemaDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => createSchema({ name: name.trim(), description: "" }),
    onSuccess: (s) => router.push(`/schemas/${s.id}`),
  });
  return (
    <Dialog open={open} onClose={onClose} title="New schema" description="An empty schema of your own. Add Fields, then publish v1."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" form="new-schema" type="submit" busy={create.isPending} busyLabel="Creating" disabled={!name.trim()}>
            Create
          </Button>
        </>
      }>
      <form id="new-schema" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}>
        <Input label="Name" value={name} onChange={(e) => setName(e.target.value)} />
        {create.isError ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{(create.error as Error).message}</p> : null}
      </form>
    </Dialog>
  );
}

/** Fork a published version of `source` (default its latest). */
export function ForkDialog({ source, onClose }: { source: ExtractionSchemaSummary | null; onClose: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  return (
    <Dialog open={source !== null} onClose={onClose} title={source ? `Fork ${source.name}` : "Fork"}
      description="A copy you own. Every Field keeps its identity, so reads already paid for are reused.">
      {source ? (
        <ForkForm key={source.id} source={source} onClose={onClose}
          onForked={(id) => {
            void queryClient.invalidateQueries({ queryKey: ["extraction-schemas"] });
            router.push(`/schemas/${id}`);
          }} />
      ) : null}
    </Dialog>
  );
}

function ForkForm({ source, onClose, onForked }: {
  source: ExtractionSchemaSummary; onClose: () => void; onForked: (id: string) => void;
}) {
  const latest = source.latest_version ?? 1;
  const [name, setName] = useState(`${source.name} (fork)`);
  const [version, setVersion] = useState(String(latest));
  const fork = useMutation({
    mutationFn: () => forkSchema(source.id, { name: name.trim() || null, version: Number(version) }),
    onSuccess: (s) => onForked(s.id),
  });
  return (
    <form onSubmit={(e) => { e.preventDefault(); fork.mutate(); }} style={{ display: "grid", gap: "var(--sp-3)" }}>
      <Input label="Name" value={name} onChange={(e) => setName(e.target.value)} />
      <Select label="Version" value={version} onChange={(e) => setVersion(e.target.value)}
        options={Array.from({ length: latest }, (_, i) => latest - i).map((v) => ({
          value: String(v), label: v === latest ? `v${v} (latest)` : `v${v}`,
        }))} />
      {fork.isError ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{(fork.error as Error).message}</p> : null}
      <div className="flex justify-end" style={{ gap: "var(--sp-2)" }}>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" type="submit" busy={fork.isPending} busyLabel="Forking">Fork</Button>
      </div>
    </form>
  );
}
