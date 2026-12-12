"use client";

/** `/schemas` (#86): every Extraction schema in one table -- FDI's system
 *  schemas first -- with its owner, latest version, draft status, Field
 *  count, the caller's last run and when it last changed. **New schema**
 *  starts an empty one; **Fork** copies a published version with lineage. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { GitFork, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import type { ExtractionSchemaSummary } from "@/lib/api/schema";
import { createSchema, forkSchema, listSchemas } from "@/lib/api/v1client";
import { serverMessage } from "@/lib/extraction";
import { formatDateTime, formatRelative } from "@/lib/format";
import { draftLabel } from "@/lib/schemaDraft";
import {
  Button,
  type DataColumn,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  Input,
  PageTitle,
  Search,
  Select,
  StatusPill,
} from "@/components/ui";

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

/** Where a schema stands, for its pill: published and clean, published with
 *  a draft ahead of it, or never published. The owner sees the draft's own
 *  words; anyone else sees only what is published. */
export function SchemaStatus({ schema, brief = false }: { schema: ExtractionSchemaSummary; brief?: boolean }) {
  if (schema.owner_kind !== "me") {
    return schema.latest_version ? <StatusPill tone="positive">Published</StatusPill> : <StatusPill tone="pending">Not published</StatusPill>;
  }
  const label = draftLabel(schema.draft.change_count, schema.draft.base_version, schema.draft.unpublished);
  if (schema.draft.unpublished) {
    // `brief`: beside a draft bar that already spells the changes out.
    return (
      <StatusPill tone="warning" title={brief ? label : undefined}>
        {brief ? "Unpublished draft" : label}
      </StatusPill>
    );
  }
  return schema.latest_version ? (
    <StatusPill tone="positive" title={label}>
      Published
    </StatusPill>
  ) : (
    <StatusPill tone="pending">{label}</StatusPill>
  );
}

/** A moment as "3 days ago", with the exact time on hover. */
export function When({ iso }: { iso: string | null | undefined }) {
  if (!iso) return <span className="text-fg-subtle">—</span>;
  return (
    <time dateTime={iso} title={formatDateTime(iso)} className="whitespace-nowrap text-fg-muted">
      {formatRelative(iso)}
    </time>
  );
}

const fieldCount = (s: ExtractionSchemaSummary) => (s.latest_version ? s.field_count : s.draft.field_count);

export function SchemaList() {
  const router = useRouter();
  const schemas = useQuery({ queryKey: ["extraction-schemas"], queryFn: listSchemas });
  const [creating, setCreating] = useState(false);
  const [forking, setForking] = useState<ExtractionSchemaSummary | null>(null);
  const [query, setQuery] = useState("");
  const all = schemas.data?.schemas;
  const rows = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const list = all ?? [];
    if (!needle) return list;
    return list.filter((s) =>
      [s.name, ownerLabel(s), lineageLabel(s) ?? ""].some((text) => text.toLowerCase().includes(needle)),
    );
  }, [all, query]);

  const columns: DataColumn<ExtractionSchemaSummary>[] = [
    {
      key: "name",
      header: "Schema",
      pinned: true,
      sortValue: (s) => s.name,
      cell: (s) => (
        <div className="min-w-0 py-1.5">
          <span className="flex items-center gap-2">
            <Link href={`/schemas/${s.id}`} className="focus-ring truncate rounded-sm font-medium text-fg hover:text-accent">
              {s.name}
            </Link>
            {s.owner_kind === "fdi" ? <StatusPill title="Read-only; fork it to edit">System</StatusPill> : null}
          </span>
          {lineageLabel(s) ? <span className="block truncate text-xs text-fg-muted">{lineageLabel(s)}</span> : null}
        </div>
      ),
    },
    { key: "owner", header: "Owner", sortValue: ownerLabel, cell: (s) => <span className="text-fg-muted">{ownerLabel(s)}</span> },
    {
      key: "version",
      header: "Version",
      sortValue: (s) => s.latest_version,
      cell: (s) => (s.latest_version ? <span className="tabular">v{s.latest_version}</span> : <span className="text-fg-subtle">—</span>),
    },
    { key: "status", header: "Status", cell: (s) => <SchemaStatus schema={s} /> },
    { key: "fields", header: "Fields", numeric: true, sortValue: fieldCount, cell: fieldCount },
    {
      key: "run",
      header: "Last run",
      isEmpty: (s) => !s.last_run_at,
      sortValue: (s) => (s.last_run_at ? new Date(s.last_run_at) : null),
      cell: (s) => <When iso={s.last_run_at} />,
    },
    {
      key: "changed",
      header: "Last changed",
      sortValue: (s) => new Date(s.updated_at),
      cell: (s) => <When iso={s.updated_at} />,
    },
  ];

  const searching = query.trim() !== "";
  return (
    <div className="flex flex-col gap-6 p-6 lg:p-8">
      <PageTitle
        title="Schemas & Extraction"
        description="The Fields FDI reads from every Report. Fork FDI's standard schema, or build your own."
        actions={
          <Button variant="primary" onClick={() => setCreating(true)}>
            <Plus aria-hidden="true" className="size-4" />
            New schema
          </Button>
        }
      />
      {schemas.isError ? (
        <ErrorState title="Schemas did not load" error={serverMessage(schemas.error)} onRetry={() => void schemas.refetch()} retrying={schemas.isFetching} />
      ) : (
        <DataTable
          caption="Extraction schemas"
          tableId="schemas"
          columns={columns}
          rows={rows}
          rowKey={(s) => s.id}
          rowLabel={(s) => s.name}
          loading={schemas.isPending}
          onRowOpen={(s) => router.push(`/schemas/${s.id}`)}
          toolbar={
            <Search
              className="w-80 max-w-full"
              label="Search schemas"
              placeholder="Search by name or owner"
              value={query}
              onChange={setQuery}
              shortcut={["/"]}
              data-page-search=""
            />
          }
          rowActions={(s) => (
            <Button
              size="sm"
              disabled={!s.latest_version}
              aria-label={`Fork ${s.name}`}
              title={s.latest_version ? "Make a copy you can edit" : "Nothing published to fork yet"}
              onClick={() => setForking(s)}
            >
              <GitFork aria-hidden="true" className="size-3.5" />
              Fork
            </Button>
          )}
          empty={
            searching ? (
              <EmptyState
                title="No schema matches that search"
                description="Search looks at a schema's name, its owner and what it was forked from."
                action={<Button onClick={() => setQuery("")}>Show all schemas</Button>}
              />
            ) : (
              <EmptyState
                title="No schemas yet"
                description="A schema lists the Fields to read from each Report. Start an empty one and add Fields to it."
                action={
                  <Button variant="primary" onClick={() => setCreating(true)}>
                    New schema
                  </Button>
                }
              />
            )
          }
        />
      )}
      <NewSchemaDialog open={creating} onClose={() => setCreating(false)} />
      <ForkDialog source={forking} onClose={() => setForking(null)} />
    </div>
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
    <Dialog
      open={open}
      onClose={onClose}
      title="New schema"
      description="An empty schema of your own. Add Fields, then publish v1."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" form="new-schema" type="submit" busy={create.isPending} busyLabel="Creating" disabled={!name.trim()}>
            Create
          </Button>
        </>
      }
    >
      <form
        id="new-schema"
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim()) create.mutate();
        }}
      >
        <Input label="Name" value={name} onChange={(e) => setName(e.target.value)} />
        {create.isError ? <ErrorState compact title="The schema was not created" error={serverMessage(create.error)} /> : null}
      </form>
    </Dialog>
  );
}

/** Fork a published version of `source` (default its latest). */
export function ForkDialog({ source, onClose }: { source: ExtractionSchemaSummary | null; onClose: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  return (
    <Dialog
      open={source !== null}
      onClose={onClose}
      title={source ? `Fork ${source.name}` : "Fork"}
      description="A copy you own. Every Field keeps its identity, so reads already paid for are reused."
    >
      {source ? (
        <ForkForm
          key={source.id}
          source={source}
          onClose={onClose}
          onForked={(id) => {
            void queryClient.invalidateQueries({ queryKey: ["extraction-schemas"] });
            router.push(`/schemas/${id}`);
          }}
        />
      ) : null}
    </Dialog>
  );
}

function ForkForm({
  source,
  onClose,
  onForked,
}: {
  source: ExtractionSchemaSummary;
  onClose: () => void;
  onForked: (id: string) => void;
}) {
  const latest = source.latest_version ?? 1;
  const [name, setName] = useState(`${source.name} (fork)`);
  const [version, setVersion] = useState(String(latest));
  const fork = useMutation({
    mutationFn: () => forkSchema(source.id, { name: name.trim() || null, version: Number(version) }),
    onSuccess: (s) => onForked(s.id),
  });
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        fork.mutate();
      }}
    >
      <Input label="Name" value={name} onChange={(e) => setName(e.target.value)} />
      <Select
        label="Version"
        value={version}
        onChange={(e) => setVersion(e.target.value)}
        options={Array.from({ length: latest }, (_, i) => latest - i).map((v) => ({
          value: String(v),
          label: v === latest ? `v${v} (latest)` : `v${v}`,
        }))}
      />
      {fork.isError ? <ErrorState compact title="The schema was not forked" error={serverMessage(fork.error)} /> : null}
      <div className="flex justify-end gap-2">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" type="submit" busy={fork.isPending} busyLabel="Forking">
          Fork
        </Button>
      </div>
    </form>
  );
}
