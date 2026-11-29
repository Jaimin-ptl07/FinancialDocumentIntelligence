"use client";

/** The schema builder (S9, #38): an Invitee's Extraction schemas, and for
 *  one of them its draft -- add, edit and remove Fields, see what changed
 *  against the published version, and publish. Every write carries the
 *  draft's revision, so two tabs never overwrite each other silently: a
 *  stale write is refused and the draft is read again. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import type { FieldInput, SchemaDraft, SchemaField } from "@/lib/api/schema";
import {
  addDraftField,
  createSchema,
  getDraft,
  getSchemaSummary,
  listSchemas,
  listSchemaVersions,
  publishDraft,
  removeDraftField,
  updateDraftField,
} from "@/lib/api/v1client";
import { PageHeader } from "@/components/shell/PageHeader";

const DATA_TYPES = ["decimal", "integer", "string", "text", "date", "boolean", "enum", "list"] as const;

export function SchemaList() {
  const router = useRouter();
  const schemas = useQuery({ queryKey: ["extraction-schemas"], queryFn: listSchemas });
  const [name, setName] = useState("");
  const [copyFrom, setCopyFrom] = useState("");
  const create = useMutation({
    mutationFn: () => createSchema({ name, description: "", copy_from: copyFrom ? { schema_id: copyFrom } : null }),
    onSuccess: (s) => router.push(`/schemas/${s.id}`),
  });
  const list = schemas.data?.schemas ?? [];
  return (
    <>
      <PageHeader eyebrow="Extraction" title="Schema builder"
        lede="The Fields FDI reads from every Report. Build your own, or start from FDI's standard schema." />
      <div style={{ padding: "var(--sp-6) var(--sp-8)", maxWidth: "64rem" }}>
        <form aria-label="Create a schema" className="flex items-end" style={{ gap: "var(--sp-3)", flexWrap: "wrap" }}
          onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}>
          <label style={{ fontSize: "var(--text-xs)" }}>
            <span className="eyebrow">New schema</span>
            <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Name" style={{ marginTop: 2 }} />
          </label>
          <label style={{ fontSize: "var(--text-xs)" }}>
            <span className="eyebrow">Start from</span>
            <select className="input" value={copyFrom} onChange={(e) => setCopyFrom(e.target.value)} style={{ marginTop: 2 }}>
              <option value="">An empty schema</option>
              {list.filter((s) => s.latest_version !== null).map((s) => (
                <option key={s.id} value={s.id}>{s.name} (v{s.latest_version})</option>
              ))}
            </select>
          </label>
          <button type="submit" className="btn btn-primary" disabled={!name.trim() || create.isPending}>Create</button>
        </form>
        {create.isError ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{(create.error as Error).message}</p> : null}
        <table className="ledger-table sheet" style={{ marginTop: "var(--sp-5)" }}>
          <caption className="sr-only">Extraction schemas</caption>
          <thead><tr><th scope="col">Schema</th><th scope="col">Owner</th><th scope="col" className="num">Fields</th><th scope="col">Published</th></tr></thead>
          <tbody>
            {list.map((s) => (
              <tr key={s.id}>
                <td><Link href={`/schemas/${s.id}`} style={{ fontWeight: 600 }}>{s.name}</Link>
                  {s.description ? <span style={{ display: "block", fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>{s.description}</span> : null}</td>
                <td style={{ fontSize: "var(--text-xs)" }}>{s.is_standard ? "FDI standard" : s.owned_by_me ? "You" : "Another Invitee"}</td>
                <td className="num data">{s.field_count}</td>
                <td className="data" style={{ fontSize: "var(--text-xs)" }}>{s.latest_version ? `v${s.latest_version}` : "Draft only"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function SchemaEditor({ schemaId }: { schemaId: string }) {
  const queryClient = useQueryClient();
  const summary = useQuery({ queryKey: ["extraction-schema", schemaId], queryFn: () => getSchemaSummary(schemaId) });
  const draft = useQuery({ queryKey: ["schema-draft", schemaId], queryFn: () => getDraft(schemaId), enabled: Boolean(summary.data?.owned_by_me) });
  const versions = useQuery({ queryKey: ["schema-versions", schemaId], queryFn: () => listSchemaVersions(schemaId) });
  const [editing, setEditing] = useState<string | "new" | null>(null);
  const [notes, setNotes] = useState("");

  const setDraft = (d: SchemaDraft) => queryClient.setQueryData(["schema-draft", schemaId], d);
  const onStale = () => void queryClient.invalidateQueries({ queryKey: ["schema-draft", schemaId] });
  const remove = useMutation({
    mutationFn: (fieldId: string) => removeDraftField(schemaId, fieldId, draft.data!.revision),
    onSuccess: setDraft,
    onError: onStale,
  });
  const publish = useMutation({
    mutationFn: () => publishDraft(schemaId, draft.data!.revision, notes),
    onSuccess: () => {
      setNotes("");
      void queryClient.invalidateQueries({ queryKey: ["schema-draft", schemaId] });
      void queryClient.invalidateQueries({ queryKey: ["schema-versions", schemaId] });
      void queryClient.invalidateQueries({ queryKey: ["extraction-schemas"] });
      void queryClient.invalidateQueries({ queryKey: ["schema-latest", schemaId] });
    },
    onError: onStale,
  });

  const s = summary.data;
  const d = draft.data;
  const changes = d?.changes;
  const changed = changes ? changes.added.length + changes.removed.length + changes.changed.length : 0;

  return (
    <>
      <PageHeader eyebrow="Schema builder" title={s?.name ?? "…"}
        lede={s ? `${s.is_standard ? "FDI standard schema" : s.owned_by_me ? "Your schema" : "Another Invitee's schema"} · ${s.latest_version ? `published v${s.latest_version}` : "not yet published"}` : undefined}>
        <Link href="/schemas" className="btn">All schemas</Link>
      </PageHeader>
      <div style={{ padding: "var(--sp-6) var(--sp-8)", maxWidth: "72rem" }}>
        {summary.isError ? <p role="alert">{(summary.error as Error).message}</p> : null}
        {s && !s.owned_by_me ? (
          <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
            Only its owner edits this schema. Create your own from it on the <Link href="/schemas" style={{ textDecoration: "underline" }}>schema list</Link> (“Start from”).
          </p>
        ) : null}
        {d ? (
          <>
            <section aria-label="Changes since the published version" className="sheet-flat" style={{ padding: "var(--sp-3) var(--sp-4)" }}>
              <div className="flex items-center justify-between" style={{ gap: "var(--sp-3)", flexWrap: "wrap" }}>
                <h2 className="eyebrow">
                  {d.unpublished ? `Unpublished changes: ${changed}` : "The draft matches the published version"}
                </h2>
                <form className="flex items-center" style={{ gap: "var(--sp-2)" }}
                  onSubmit={(e) => { e.preventDefault(); publish.mutate(); }}>
                  <label className="sr-only" htmlFor="publish-notes">Release notes</label>
                  <input id="publish-notes" className="input" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="What changed (optional)" style={{ width: "20rem" }} />
                  <button type="submit" className="btn btn-primary" disabled={!d.unpublished || publish.isPending}>
                    {publish.isPending ? "Publishing" : "Publish"}
                  </button>
                </form>
              </div>
              {changes && changed > 0 ? (
                <ul style={{ fontSize: "var(--text-sm)", marginTop: "var(--sp-2)" }}>
                  {changes.added.map((f) => <li key={`a${f.field_id}`}><span className="data">+</span> {f.name} <span style={{ color: "var(--ink-soft)" }}>added</span></li>)}
                  {changes.removed.map((f) => <li key={`r${f.field_id}`} style={{ textDecoration: "line-through" }}><span className="data">−</span> {f.name}</li>)}
                  {changes.changed.map((f) => <li key={`c${f.field_id}`}><span className="data">~</span> {f.name} <span style={{ color: "var(--ink-soft)" }}>changed: {f.changed.join(", ")}</span></li>)}
                </ul>
              ) : null}
              {publish.isError ? <p role="alert" style={{ fontSize: "var(--text-xs)" }}>{(publish.error as Error).message}</p> : null}
            </section>

            <div className="flex items-center justify-between" style={{ marginTop: "var(--sp-5)" }}>
              <h2 className="eyebrow">Fields ({d.fields.length})</h2>
              <button type="button" className="btn" onClick={() => setEditing("new")} disabled={editing === "new"}>Add a Field</button>
            </div>
            {editing === "new" ? (
              <FieldForm schemaId={schemaId} draft={d} field={null} onSaved={(nd) => { setDraft(nd); setEditing(null); }} onCancel={() => setEditing(null)} onStale={onStale} />
            ) : null}
            <table className="ledger-table sheet" style={{ marginTop: "var(--sp-2)" }}>
              <caption className="sr-only">Draft Fields</caption>
              <thead><tr><th scope="col">Field</th><th scope="col">Type</th><th scope="col">Group</th><th scope="col"><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {d.fields.map((f) => (
                  editing === f.field_id ? (
                    <tr key={f.field_id}><td colSpan={4}>
                      <FieldForm schemaId={schemaId} draft={d} field={f} onSaved={(nd) => { setDraft(nd); setEditing(null); }} onCancel={() => setEditing(null)} onStale={onStale} />
                    </td></tr>
                  ) : (
                    <tr key={f.field_id}>
                      <td><span style={{ fontWeight: 500 }}>{f.name}</span>
                        {f.description ? <span style={{ display: "block", fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>{f.description}</span> : null}</td>
                      <td className="data" style={{ fontSize: "var(--text-xs)" }}>{f.data_type}{f.unit ? ` · ${f.unit}` : ""}{f.origin === "derived" ? " · derived" : ""}</td>
                      <td style={{ fontSize: "var(--text-xs)" }}>{f.group ?? "—"}</td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <button type="button" className="btn" style={{ padding: "0 var(--sp-2)", fontSize: "var(--text-xs)" }} onClick={() => setEditing(f.field_id)}>Edit</button>{" "}
                        <button type="button" className="btn" style={{ padding: "0 var(--sp-2)", fontSize: "var(--text-xs)" }} disabled={remove.isPending}
                          aria-label={`Remove ${f.name}`} onClick={() => remove.mutate(f.field_id)}>Remove</button>
                      </td>
                    </tr>
                  )
                ))}
              </tbody>
            </table>
            {remove.isError ? <p role="alert" style={{ fontSize: "var(--text-xs)" }}>{(remove.error as Error).message}</p> : null}
          </>
        ) : null}

        <h2 className="eyebrow" style={{ marginTop: "var(--sp-6)" }}>Published versions</h2>
        <ul style={{ marginTop: "var(--sp-1)", fontSize: "var(--text-sm)" }}>
          {(versions.data?.versions ?? []).map((v) => (
            <li key={v.version} style={{ padding: "2px 0" }}>
              <span className="data">v{v.version}</span> · {v.field_count} Fields · {new Date(v.published_at).toLocaleDateString()}
              {v.notes ? <span style={{ color: "var(--ink-soft)" }}> — {v.notes}</span> : null}
            </li>
          ))}
        </ul>
      </div>
    </>
  );
}

function FieldForm({ schemaId, draft, field, onSaved, onCancel, onStale }: {
  schemaId: string; draft: SchemaDraft; field: SchemaField | null;
  onSaved: (d: SchemaDraft) => void; onCancel: () => void; onStale: () => void;
}) {
  const [form, setForm] = useState({
    name: field?.name ?? "",
    description: field?.description ?? "",
    data_type: field?.data_type ?? "decimal",
    unit: field?.unit ?? "",
    group: field?.group ?? draft.groups[0]?.key ?? "",
    instructions: field?.instructions ?? "",
    aliases: (field?.aliases ?? []).join(", "),
    required: field?.required ?? false,
  });
  const set = <K extends keyof typeof form>(k: K, v: (typeof form)[K]) => setForm({ ...form, [k]: v });
  const body = {
    name: form.name.trim(),
    description: form.description,
    data_type: form.data_type,
    unit: form.unit || null,
    group: form.group || null,
    instructions: form.instructions,
    aliases: form.aliases.split(",").map((a) => a.trim()).filter(Boolean),
    required: form.required,
  };
  const save = useMutation({
    mutationFn: () =>
      field
        ? updateDraftField(schemaId, field.field_id, draft.revision, body)
        : addDraftField(schemaId, draft.revision, body as FieldInput),
    onSuccess: onSaved,
    onError: onStale,
  });
  return (
    <form aria-label={field ? `Edit ${field.name}` : "New Field"} className="sheet-flat"
      style={{ padding: "var(--sp-3)", marginTop: "var(--sp-2)", display: "grid", gap: "var(--sp-2)", gridTemplateColumns: "repeat(auto-fit, minmax(14rem, 1fr))" }}
      onSubmit={(e) => { e.preventDefault(); if (body.name) save.mutate(); }}>
      <label style={{ fontSize: "var(--text-xs)" }}>Name<input className="input" required value={form.name} onChange={(e) => set("name", e.target.value)} style={{ marginTop: 2 }} /></label>
      <label style={{ fontSize: "var(--text-xs)" }}>Type
        <select className="input" value={form.data_type} onChange={(e) => set("data_type", e.target.value)} style={{ marginTop: 2 }}>
          {DATA_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
      </label>
      <label style={{ fontSize: "var(--text-xs)" }}>Unit<input className="input" value={form.unit} onChange={(e) => set("unit", e.target.value)} placeholder="e.g. INR crore" style={{ marginTop: 2 }} /></label>
      <label style={{ fontSize: "var(--text-xs)" }}>Group
        <select className="input" value={form.group} onChange={(e) => set("group", e.target.value)} style={{ marginTop: 2 }}>
          <option value="">None</option>
          {draft.groups.map((g) => <option key={g.key} value={g.key}>{g.title || g.key}</option>)}
        </select>
      </label>
      <label style={{ fontSize: "var(--text-xs)", gridColumn: "1 / -1" }}>Description<input className="input" value={form.description} onChange={(e) => set("description", e.target.value)} style={{ marginTop: 2 }} /></label>
      <label style={{ fontSize: "var(--text-xs)", gridColumn: "1 / -1" }}>How to read it<textarea className="input" rows={2} value={form.instructions} onChange={(e) => set("instructions", e.target.value)} style={{ marginTop: 2 }} /></label>
      <label style={{ fontSize: "var(--text-xs)" }}>Also printed as (comma-separated)<input className="input" value={form.aliases} onChange={(e) => set("aliases", e.target.value)} style={{ marginTop: 2 }} /></label>
      <label className="flex items-center" style={{ gap: "var(--sp-2)", fontSize: "var(--text-xs)" }}>
        <input type="checkbox" checked={form.required} onChange={(e) => set("required", e.target.checked)} /> Required (a missing value needs review)
      </label>
      <div className="flex" style={{ gap: "var(--sp-2)", gridColumn: "1 / -1" }}>
        <button type="submit" className="btn btn-primary" disabled={!body.name || save.isPending}>{save.isPending ? "Saving" : "Save to draft"}</button>
        <button type="button" className="btn" onClick={onCancel}>Cancel</button>
      </div>
      {save.isError ? (
        <p role="alert" style={{ fontSize: "var(--text-xs)", gridColumn: "1 / -1" }}>
          {(save.error as Error).message}
        </p>
      ) : null}
    </form>
  );
}
