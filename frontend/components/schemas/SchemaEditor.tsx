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
import { useMemo, useState } from "react";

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
import { Button, Dialog, EmptyState, Input, Skeleton } from "@/components/ui";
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
    <div className="schema-workbench" style={{ display: "grid", gridTemplateColumns: "minmax(14rem, 20rem) 1fr", gap: 0, minHeight: "28rem" }}>
      <aside className="sheet-flat" style={{ borderRight: "1px solid var(--rule-soft)", overflow: "auto", maxHeight: "70vh" }}>
        <div className="flex items-end" style={{ gap: "var(--sp-2)", padding: "var(--sp-3) var(--sp-4)" }}>
          <div style={{ flex: 1 }}>
            <Input label="Find a Field" hideLabel placeholder="Find by label, tag or alias" value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
          {edit ? (
            <Button size="sm" onClick={() => {
              const f = newField(crypto.randomUUID(), field?.group ?? null);
              edit([...fields, f]);
              setSelected(f.field_id);
            }}>Add a Field</Button>
          ) : null}
        </div>
        <ModuleTree fields={fields} groups={groups} query={query} selected={field?.field_id ?? null}
          onSelect={setSelected} flagged={flagged}
          onMove={edit ? (moving, before) => edit(moveField(fields, moving, before)) : undefined} />
      </aside>
      <section aria-label="Field" style={{ padding: "var(--sp-5) var(--sp-6)", minWidth: 0 }}>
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
          <EmptyState title="No Fields yet" description={edit ? "Add a Field to start the schema." : "This version has no Fields."} />
        )}
      </section>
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
  if (latest.isError) return <p role="alert">{(latest.error as Error).message}</p>;
  if (!latest.data) return <Skeleton height="12rem" />;
  return <FieldWorkbench fields={latest.data.fields} groups={latest.data.groups} readOnly />;
}

function OwnDraft({ schema }: { schema: ExtractionSchemaSummary }) {
  const draft = useQuery({ queryKey: draftKey(schema.id), queryFn: () => getDraft(schema.id) });
  if (draft.isError) return <p role="alert">{(draft.error as Error).message}</p>;
  if (!draft.data) return <Skeleton height="12rem" />;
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
    <div>
      <section aria-label="Draft" className="sheet-flat"
        style={{ position: "sticky", top: 0, zIndex: 1, padding: "var(--sp-3) var(--sp-4)", marginBottom: "var(--sp-3)", background: "var(--leaf)" }}>
        <div className="flex items-center justify-between" style={{ gap: "var(--sp-3)", flexWrap: "wrap" }}>
          <p style={{ fontSize: "var(--text-sm)", fontWeight: 600 }}>
            {draftLabel(changes, draft.base_version, draft.unpublished)}
            {dirty ? <span style={{ fontWeight: 400, color: "var(--ink-soft)" }}> · unsaved edits</span> : null}
          </p>
          <div className="flex" style={{ gap: "var(--sp-2)", flexWrap: "wrap" }}>
            <Button onClick={() => save.mutate()} disabled={!dirty} busy={save.isPending} busyLabel="Saving">Save draft</Button>
            <Button onClick={() => validate.mutate()} busy={validate.isPending} busyLabel="Validating">Validate</Button>
            <Button variant="primary" onClick={() => setPublishing(true)} disabled={dirty || !draft.unpublished}
              title={dirty ? "Save the draft first" : !draft.unpublished ? "Nothing to publish" : undefined}>
              Publish as v{next}
            </Button>
            <Button variant="ghost" onClick={() => (draft.unpublished ? setDiscarding(true) : setFields(draft.fields))}
              disabled={!dirty && !draft.unpublished}>
              Discard draft
            </Button>
          </div>
        </div>
        {failure ? (
          <p role="alert" style={{ fontSize: "var(--text-sm)", marginTop: "var(--sp-2)" }}>
            {failure.status === 409 ? "Someone saved this draft first. " : ""}
            {failure.message}{" "}
            {failure.status === 409 ? <Button size="sm" onClick={refresh}>Load the latest draft</Button> : null}
          </p>
        ) : null}
        {validation ? <ValidationResults result={validation} fields={fields} /> : null}
        {validate.isError ? <p role="alert">{(validate.error as Error).message}</p> : null}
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
      {name(i.field_id) ? <strong>{name(i.field_id)}: </strong> : null}
      {i.message}
    </li>
  );
  return (
    <section aria-label="Validation results" style={{ marginTop: "var(--sp-3)", fontSize: "var(--text-sm)" }}>
      {result.valid && result.warnings.length === 0 ? (
        <p className="ui-status" data-state="verified"><span aria-hidden="true">✓</span>No problems found in {result.field_count} Fields.</p>
      ) : null}
      {result.errors.length ? (
        <>
          <p className="ui-status" data-state="failed"><span aria-hidden="true">✕</span>
            {result.errors.length} {result.errors.length === 1 ? "error" : "errors"} — saving or publishing is refused until fixed
          </p>
          <ul style={{ marginTop: "var(--sp-1)", paddingLeft: "var(--sp-4)", listStyle: "disc" }}>{result.errors.map(line)}</ul>
        </>
      ) : null}
      {result.warnings.length ? (
        <>
          <p style={{ marginTop: "var(--sp-2)", fontWeight: 600 }}>
            {result.warnings.length} {result.warnings.length === 1 ? "warning" : "warnings"}
          </p>
          <ul style={{ marginTop: "var(--sp-1)", paddingLeft: "var(--sp-4)", listStyle: "disc", color: "var(--ink-soft)" }}>{result.warnings.map(line)}</ul>
        </>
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
      <form id="publish-version" onSubmit={(e) => { e.preventDefault(); if (note.trim()) publish.mutate(); }}>
        <label htmlFor="change-note" className="eyebrow field-label">Change note</label>
        <textarea id="change-note" className="input" rows={3} required value={note} onChange={(e) => setNote(e.target.value)}
          placeholder="e.g. Adds operating margin; rewords capex" />
        <span className="field-hint">Required. Shown in the version history.</span>
        {publish.isError ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{(publish.error as Error).message}</p> : null}
      </form>
    </Dialog>
  );
}
