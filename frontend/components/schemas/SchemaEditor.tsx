"use client";

/** The Editor tab of `/schemas/[id]` (#86): the module/section tree on the
 *  left, the selected Field in the centre, and the draft's state always in
 *  view with its four actions -- Save draft, Validate, Publish as vN+1 (a
 *  change note is required) and Discard draft.
 *
 *  Edits stay local until **Save draft**, which replaces the whole draft in
 *  one compare-and-set write (order included, so dragging in the tree is an
 *  edit like any other). A save from a stale tab is refused (409) and says
 *  so. A schema the caller cannot edit -- a system schema, or someone
 *  else's -- shows its latest version read-only. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useMemo, useState } from "react";

import { serverMessage } from "@/lib/extraction";
import type { ExtractionSchemaSummary, SchemaDraft, SchemaField, SchemaValidation } from "@/lib/api/schema";
import {
  discardDraft,
  getDraft,
  getLatestVersion,
  publishDraft,
  replaceDraft,
  validateDraft,
} from "@/lib/api/v1client";
import {
  draftLabel,
  issuesByField,
  moveField,
  newField,
  nudgeField,
  sameFields,
  toFieldInput,
} from "@/lib/schemaDraft";
import { Button, Dialog, EmptyState, ErrorState, Search, SkeletonText, StatusPill } from "@/components/ui";
import { TextArea } from "./controls";
import { FieldEditor } from "./FieldEditor";
import { ModuleTree } from "./ModuleTree";

export const draftKey = (schemaId: string) => ["schema-draft", schemaId] as const;

export function SchemaEditor({ schema }: { schema: ExtractionSchemaSummary }) {
  return schema.owned_by_me ? <OwnDraft schema={schema} /> : <ReadOnlySchema schema={schema} />;
}

/** Tree + Field editor over a list of Fields; shared by the draft, the
 *  read-only latest version, and a version viewed from the Versions tab. */
export function FieldWorkbench({
  fields,
  groups,
  readOnly,
  onChange,
  issues,
}: {
  fields: SchemaField[];
  groups: SchemaDraft["groups"];
  readOnly: boolean;
  onChange?: (next: SchemaField[]) => void;
  issues?: SchemaValidation | null;
}) {
  const [selected, setSelected] = useState<string | null>(fields[0]?.field_id ?? null);
  const [query, setQuery] = useState("");
  const field = fields.find((f) => f.field_id === selected) ?? fields[0] ?? null;
  const byField = useMemo(
    () => issuesByField([...(issues?.errors ?? []), ...(issues?.warnings ?? [])]),
    [issues],
  );
  const flagged = useMemo(() => new Set((issues?.errors ?? []).map((e) => e.field_id ?? "")), [issues]);
  const edit = onChange && !readOnly ? onChange : undefined;

  return (
    <div className="grid min-w-0 grid-cols-[minmax(13rem,18rem)_minmax(0,1fr)] overflow-hidden rounded-lg border border-line bg-surface-1">
      <aside className="flex max-h-[calc(100dvh-var(--chrome-h))] min-w-0 flex-col border-r border-line">
        <div className="flex items-center gap-2 border-b border-line p-2">
          <Search className="min-w-0 flex-1" label="Find a Field" placeholder="Find by label, tag or alias" value={query} onChange={setQuery} />
          {edit ? (
            <Button size="sm" aria-label="Add a Field" title="Add a Field" onClick={() => {
              const f = newField(crypto.randomUUID(), field?.group ?? null);
              edit([...fields, f]);
              setSelected(f.field_id);
            }}>
              <Plus aria-hidden="true" className="size-3.5" />
              Add
            </Button>
          ) : null}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">
          <ModuleTree fields={fields} groups={groups} query={query} selected={field?.field_id ?? null}
            onSelect={setSelected} flagged={flagged}
            onMove={edit ? (moving, before) => edit(moveField(fields, moving, before)) : undefined} />
        </div>
      </aside>
      <section aria-label="Field" className="min-w-0 p-5">
        {field ? (
          <FieldEditor key={field.field_id} field={field} groups={groups} readOnly={!edit}
            issues={byField.get(field.field_id) ?? []}
            onChange={(next) => edit?.(fields.map((f) => (f.field_id === next.field_id ? next : f)))}
            onRemove={edit ? () => {
              const i = fields.findIndex((f) => f.field_id === field.field_id);
              const rest = fields.filter((f) => f.field_id !== field.field_id);
              edit(rest);
              setSelected(rest[Math.min(i, rest.length - 1)]?.field_id ?? null);
            } : undefined}
            onNudge={edit ? (step) => edit(nudgeField(fields, field.field_id, step)) : undefined} />
        ) : (
          <EmptyState title="No Fields yet" description={edit ? "A Field is one figure or fact to read from each Report." : "This version has no Fields."}
            action={edit ? (
              <Button variant="primary" onClick={() => {
                const f = newField(crypto.randomUUID(), null);
                edit([f]);
                setSelected(f.field_id);
              }}>Add the first Field</Button>
            ) : undefined} />
        )}
      </section>
    </div>
  );
}

function Loading() {
  return (
    <div aria-busy="true" className="rounded-lg border border-line bg-surface-1 p-4">
      <span className="sr-only">Loading the Fields</span>
      <SkeletonText lines={6} />
    </div>
  );
}

function ReadOnlySchema({ schema }: { schema: ExtractionSchemaSummary }) {
  const latest = useQuery({
    queryKey: ["schema-latest", schema.id],
    queryFn: () => getLatestVersion(schema.id),
    enabled: schema.latest_version !== null,
  });
  if (schema.latest_version === null) {
    return <EmptyState title="Nothing published yet" description="Only its owner can see this schema's draft." />;
  }
  if (latest.isError) {
    return <ErrorState title="The Fields did not load" error={serverMessage(latest.error)} onRetry={() => void latest.refetch()} retrying={latest.isFetching} />;
  }
  if (!latest.data) return <Loading />;
  return <FieldWorkbench fields={latest.data.fields} groups={latest.data.groups} readOnly />;
}

function OwnDraft({ schema }: { schema: ExtractionSchemaSummary }) {
  const draft = useQuery({ queryKey: draftKey(schema.id), queryFn: () => getDraft(schema.id) });
  if (draft.isError) {
    return <ErrorState title="The draft did not load" error={serverMessage(draft.error)} onRetry={() => void draft.refetch()} retrying={draft.isFetching} />;
  }
  if (!draft.data) return <Loading />;
  // Remounted on every new revision: local edits start again from what the
  // server now holds.
  return <DraftEditor key={draft.data.revision} schemaId={schema.id} draft={draft.data} />;
}

function DraftEditor({ schemaId, draft }: { schemaId: string; draft: SchemaDraft }) {
  const queryClient = useQueryClient();
  const [fields, setFields] = useState<SchemaField[]>(draft.fields);
  const [validation, setValidation] = useState<SchemaValidation | null>(null);
  const [publishing, setPublishing] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const dirty = !sameFields(fields, draft.fields);
  const changes = draft.changes.added.length + draft.changes.removed.length + draft.changes.changed.length;
  const next = (draft.base_version ?? 0) + 1;

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: draftKey(schemaId) });
    void queryClient.invalidateQueries({ queryKey: ["extraction-schemas"] });
    void queryClient.invalidateQueries({ queryKey: ["extraction-schema", schemaId] });
  };
  const accept = (d: SchemaDraft) => {
    queryClient.setQueryData(draftKey(schemaId), d);
    void queryClient.invalidateQueries({ queryKey: ["extraction-schema", schemaId] });
    void queryClient.invalidateQueries({ queryKey: ["extraction-schemas"] });
  };

  const save = useMutation({
    mutationFn: () => replaceDraft(schemaId, {
      revision: draft.revision,
      fields: fields.map(toFieldInput),
      groups: draft.groups,
      review_threshold: draft.review_threshold,
    }),
    onSuccess: accept,
  });
  const validate = useMutation({
    mutationFn: () => validateDraft(schemaId, {
      fields: fields.map((f) => toFieldInput(f) as Record<string, unknown>),
      groups: draft.groups as unknown as Record<string, unknown>[],
    }),
    onSuccess: setValidation,
  });
  const discard = useMutation({
    mutationFn: () => discardDraft(schemaId, draft.revision),
    onSuccess: (d) => { setDiscarding(false); accept(d); },
  });

  const failure = (save.error ?? discard.error) as (Error & { status?: number }) | null;

  return (
    <div className="flex flex-col gap-3">
      <section aria-label="Draft" className="sticky top-(--chrome-h) z-10 rounded-lg border border-line bg-surface-1 px-4 py-2.5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-fg">
            {draftLabel(changes, draft.base_version, draft.unpublished)}
            {dirty ? <StatusPill tone="warning">unsaved edits</StatusPill> : null}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="ghost" onClick={() => (draft.unpublished ? setDiscarding(true) : setFields(draft.fields))}
              disabled={!dirty && !draft.unpublished}>
              Discard draft
            </Button>
            <Button onClick={() => validate.mutate()} busy={validate.isPending} busyLabel="Validating">Validate</Button>
            <Button onClick={() => save.mutate()} disabled={!dirty} busy={save.isPending} busyLabel="Saving">Save draft</Button>
            <Button variant="primary" onClick={() => setPublishing(true)} disabled={dirty || !draft.unpublished}
              title={dirty ? "Save the draft first" : !draft.unpublished ? "Nothing to publish" : undefined}>
              Publish as v{next}
            </Button>
          </div>
        </div>
        {failure ? (
          <div role="alert" className="mt-2 flex flex-wrap items-center gap-2 rounded-md border border-negative-line bg-negative-subtle px-3 py-2 text-sm text-fg">
            <span className="min-w-0 flex-1">
              {failure.status === 409 ? "Someone saved this draft first. " : ""}
              {failure.message}
            </span>
            {failure.status === 409 ? <Button size="sm" onClick={refresh}>Load the latest draft</Button> : null}
          </div>
        ) : null}
        {validation ? <ValidationResults result={validation} fields={fields} /> : null}
        {validate.isError ? <ErrorState compact className="mt-2" title="Validation did not run" error={serverMessage(validate.error)} onRetry={() => validate.mutate()} /> : null}
      </section>

      <FieldWorkbench fields={fields} groups={draft.groups} readOnly={false} onChange={setFields} issues={validation} />

      <PublishDialog open={publishing} onClose={() => setPublishing(false)} schemaId={schemaId}
        revision={draft.revision} version={next} changes={changes}
        onPublished={() => {
          setPublishing(false);
          refresh();
          void queryClient.invalidateQueries({ queryKey: ["schema-versions", schemaId] });
          void queryClient.invalidateQueries({ queryKey: ["schema-latest", schemaId] });
        }} />
      <Dialog open={discarding} onClose={() => setDiscarding(false)} title="Discard the draft?"
        description={draft.base_version ? `The draft goes back to v${draft.base_version}. Unpublished changes are lost.` : "The draft is emptied. Unpublished changes are lost."}
        footer={
          <>
            <Button onClick={() => setDiscarding(false)}>Keep the draft</Button>
            <Button variant="danger" busy={discard.isPending} busyLabel="Discarding" onClick={() => discard.mutate()}>Discard draft</Button>
          </>
        } />
    </div>
  );
}

export function ValidationResults({ result, fields }: { result: SchemaValidation; fields: SchemaField[] }) {
  const name = (id: string | null) => (id ? fields.find((f) => f.field_id === id)?.name : undefined);
  const line = (i: SchemaValidation["errors"][number], n: number) => (
    <li key={n}>
      {name(i.field_id) ? <span className="font-medium text-fg">{name(i.field_id)}: </span> : null}
      {i.message}
    </li>
  );
  const errors = result.errors.length;
  const warnings = result.warnings.length;
  return (
    <section aria-label="Validation results" className="mt-2 flex flex-col gap-2 border-t border-line pt-2 text-sm">
      {result.valid && warnings === 0 ? (
        <p><StatusPill tone="positive">No problems found in {result.field_count} Fields.</StatusPill></p>
      ) : null}
      {errors ? (
        <div>
          <p>
            <StatusPill tone="negative">
              {errors} {errors === 1 ? "error" : "errors"} — saving or publishing is refused until fixed
            </StatusPill>
          </p>
          <ul className="mt-1 list-disc pl-5 text-fg">{result.errors.map(line)}</ul>
        </div>
      ) : null}
      {warnings ? (
        <div>
          <p>
            <StatusPill tone="warning">
              {warnings} {warnings === 1 ? "warning" : "warnings"}
            </StatusPill>
          </p>
          <ul className="mt-1 list-disc pl-5 text-fg-muted">{result.warnings.map(line)}</ul>
        </div>
      ) : null}
    </section>
  );
}

function PublishDialog({ open, onClose, schemaId, revision, version, changes, onPublished }: {
  open: boolean; onClose: () => void; schemaId: string; revision: number; version: number;
  changes: number; onPublished: () => void;
}) {
  const [note, setNote] = useState("");
  const publish = useMutation({
    mutationFn: () => publishDraft(schemaId, revision, note.trim()),
    onSuccess: () => { setNote(""); onPublished(); },
  });
  return (
    <Dialog open={open} onClose={onClose} title={`Publish as v${version}`}
      description={`Freezes the draft${changes ? ` (${changes} ${changes === 1 ? "change" : "changes"})` : ""} as an immutable version. Say what changed.`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" form="publish-version" type="submit" disabled={!note.trim()} busy={publish.isPending} busyLabel="Publishing">
            Publish v{version}
          </Button>
        </>
      }>
      <form id="publish-version" className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); if (note.trim()) publish.mutate(); }}>
        <TextArea label="Change note" hint="Required. Shown in the version history." rows={3} required value={note}
          onChange={(e) => setNote(e.target.value)} placeholder="e.g. Adds operating margin; rewords capex" />
        {publish.isError ? <ErrorState compact title="The draft was not published" error={serverMessage(publish.error)} /> : null}
      </form>
    </Dialog>
  );
}
