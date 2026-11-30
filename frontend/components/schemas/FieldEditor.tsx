"use client";

/** The centre of the schema editor: one Field's definition -- label, tag,
 *  data type, unit, periods, statement, group (and so its basis), required,
 *  how to read it, aliases, validation rules and, for a derived Field, its
 *  formula. Controlled: every change goes to `onChange` and stays local
 *  until the draft is saved. `readOnly` shows the same form, disabled.
 *
 *  Ported from the legacy `components/schema/FieldEditor` (#82 left it for
 *  #86) onto `/api/v1` Fields. */

import type { ReactNode } from "react";
import { useState } from "react";

import type { SchemaField, SchemaGroup, ValidationIssue } from "@/lib/api/schema";
import { DATA_TYPES, STATEMENT_LABELS, sectionOf } from "@/lib/schemaDraft";
import { Button } from "@/components/ui/Button";

type Derivation = { method?: string; inputs?: (string | { tag?: string; weight?: number })[] };

function Row({ htmlFor, label, hint, children, wide = false }: {
  htmlFor?: string; label: string; hint?: string; children: ReactNode; wide?: boolean;
}) {
  return (
    <div style={{ gridColumn: wide ? "1 / -1" : undefined }}>
      {htmlFor ? (
        <label htmlFor={htmlFor} className="eyebrow field-label">{label}</label>
      ) : (
        <span className="eyebrow field-label">{label}</span>
      )}
      {children}
      {hint ? <span className="field-hint">{hint}</span> : null}
    </div>
  );
}

/** A list edited as text, one entry per line (or comma-separated). The box
 *  keeps the raw text and normalises only on the way out, so the newline
 *  being typed is not swallowed. Keyed on the Field by its parent. */
function ListBox({ id, values, onChange, rows = 3, separator = "\n", disabled }: {
  id: string; values: string[]; onChange: (next: string[]) => void; rows?: number;
  separator?: "\n" | ","; disabled?: boolean;
}) {
  const [text, setText] = useState(() => values.join(separator === "," ? ", " : "\n"));
  const parse = (raw: string) => raw.split(separator === "," ? /[,\n]/ : "\n").map((v) => v.trim()).filter(Boolean);
  return separator === "," ? (
    <input id={id} className="input data" value={text} disabled={disabled}
      onChange={(e) => { setText(e.target.value); onChange(parse(e.target.value)); }} />
  ) : (
    <textarea id={id} rows={rows} className="input data" value={text} disabled={disabled}
      onChange={(e) => { setText(e.target.value); onChange(parse(e.target.value)); }} />
  );
}

/** A number kept as typed: a half-typed "-" is not thrown away. Blank
 *  removes the rule. */
function NumberBox({ id, value, onChange, disabled }: {
  id: string; value: unknown; onChange: (next: number | null) => void; disabled?: boolean;
}) {
  const [text, setText] = useState(() => (typeof value === "number" ? String(value) : ""));
  return (
    <input id={id} className="input data" inputMode="decimal" value={text} disabled={disabled}
      onChange={(e) => {
        setText(e.target.value);
        const n = Number(e.target.value);
        if (e.target.value.trim() === "") onChange(null);
        else if (Number.isFinite(n)) onChange(n);
      }} />
  );
}

function derivationInputs(d: Derivation | null): string[] {
  return (d?.inputs ?? [])
    .map((i) => (typeof i === "string" ? i : (i.weight ?? 1) < 0 ? `-${i.tag ?? ""}` : (i.tag ?? "")))
    .filter(Boolean);
}

export function FieldEditor({
  field,
  groups,
  onChange,
  readOnly = false,
  issues = [],
  onRemove,
  onNudge,
}: {
  field: SchemaField;
  groups: SchemaGroup[];
  onChange: (next: SchemaField) => void;
  readOnly?: boolean;
  issues?: ValidationIssue[];
  onRemove?: () => void;
  onNudge?: (step: -1 | 1) => void;
}) {
  const patch = (part: Partial<SchemaField>) => onChange({ ...field, ...part });
  const rules = (field.validation ?? {}) as Record<string, unknown>;
  const setRule = (key: string, value: unknown) => {
    const next = { ...rules };
    if (value === null || value === false || value === "") delete next[key];
    else next[key] = value;
    patch({ validation: next });
  };
  const derivation = field.derivation as Derivation | null;
  const section = sectionOf(field, groups);
  const id = (k: string) => `field-${k}`;
  const key = field.field_id;

  return (
    <div>
      <div style={{ marginBottom: "var(--sp-5)", paddingBottom: "var(--sp-4)", borderBottom: "1px solid var(--rule-soft)" }}>
        <div className="flex items-start justify-between" style={{ gap: "var(--sp-3)" }}>
          <div style={{ minWidth: 0 }}>
            <div className="eyebrow">Field</div>
            <h2 className="display" style={{ fontSize: "var(--text-lg)", marginTop: "var(--sp-1)" }}>{field.name || "Untitled Field"}</h2>
            <p className="data" style={{ marginTop: "var(--sp-1)", fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
              {field.tag ?? field.field_id} · read in {section.title}
              {section.basis ? ` (basis: ${section.basis})` : ""}
            </p>
          </div>
          {!readOnly ? (
            <div className="flex shrink-0" style={{ gap: "var(--sp-1)" }}>
              {onNudge ? (
                <>
                  <Button size="sm" variant="ghost" onClick={() => onNudge(-1)}>Move up</Button>
                  <Button size="sm" variant="ghost" onClick={() => onNudge(1)}>Move down</Button>
                </>
              ) : null}
              {onRemove ? <Button size="sm" variant="danger" onClick={onRemove}>Remove Field</Button> : null}
            </div>
          ) : null}
        </div>
        {issues.length ? (
          <ul aria-label="Problems with this Field" style={{ marginTop: "var(--sp-3)", fontSize: "var(--text-sm)" }}>
            {issues.map((i, n) => (
              <li key={n} style={{ color: "var(--state-failed-fg)" }}>{i.message}</li>
            ))}
          </ul>
        ) : null}
      </div>

      <fieldset disabled={readOnly} aria-label={`Definition of ${field.name}`}
        style={{ display: "grid", gap: "var(--sp-4)", gridTemplateColumns: "repeat(auto-fit, minmax(13rem, 1fr))", border: 0, padding: 0, margin: 0 }}>
        <Row htmlFor={id("name")} label="Label">
          <input id={id("name")} className="input" value={field.name} onChange={(e) => patch({ name: e.target.value })} />
        </Row>
        <Row htmlFor={id("tag")} label="Concept tag" hint="The standard taxonomy's code, e.g. PATR.">
          <input id={id("tag")} className="input data" value={field.tag ?? ""} onChange={(e) => patch({ tag: e.target.value.trim() || null })} />
        </Row>
        <Row htmlFor={id("type")} label="Data type">
          <select id={id("type")} className="input data" value={field.data_type} onChange={(e) => patch({ data_type: e.target.value })}>
            {DATA_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
        </Row>
        <Row htmlFor={id("unit")} label="Unit">
          <input id={id("unit")} className="input" value={field.unit ?? ""} placeholder="e.g. INR crore" onChange={(e) => patch({ unit: e.target.value || null })} />
        </Row>
        <Row htmlFor={id("statement")} label="Statement">
          <select id={id("statement")} className="input" value={field.statement ?? ""} onChange={(e) => patch({ statement: e.target.value || null })}>
            <option value="">None</option>
            {Object.entries(STATEMENT_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </Row>
        <Row htmlFor={id("group")} label="Group" hint="Fields in one group are retrieved together; the group sets the basis.">
          <select id={id("group")} className="input" value={field.group ?? ""} onChange={(e) => patch({ group: e.target.value || null })}>
            <option value="">Automatic</option>
            {groups.map((g) => <option key={g.key} value={g.key}>{g.title || g.key}</option>)}
          </select>
        </Row>
        <Row label="Periods">
          <div className="flex" style={{ gap: "var(--sp-3)", fontSize: "var(--text-sm)" }}>
            {(["current", "prior"] as const).map((p) => (
              <label key={p} className="flex items-center" style={{ gap: "var(--sp-1)" }}>
                <input type="checkbox" checked={field.periods.includes(p)}
                  onChange={(e) => patch({ periods: e.target.checked ? [...field.periods.filter((x) => x !== p), p] : field.periods.filter((x) => x !== p) })} />
                {p === "current" ? "Current year" : "Prior year"}
              </label>
            ))}
          </div>
        </Row>
        <Row label="Required">
          <label className="flex items-center" style={{ gap: "var(--sp-2)", fontSize: "var(--text-sm)" }}>
            <input type="checkbox" checked={field.required} onChange={(e) => patch({ required: e.target.checked })} />
            A missing value needs review
          </label>
        </Row>
        <Row htmlFor={id("description")} label="Description" hint="What this figure is, in the filing's own terms." wide>
          <textarea id={id("description")} rows={2} className="input" value={field.description} onChange={(e) => patch({ description: e.target.value })} />
        </Row>
        <Row htmlFor={id("instructions")} label="How to read it" hint="Sent to the model with the retrieved context. Blank uses the default." wide>
          <textarea id={id("instructions")} rows={4} className="input" value={field.instructions} onChange={(e) => patch({ instructions: e.target.value })} />
        </Row>
        <Row htmlFor={id("aliases")} label="Aliases" hint="One wording per line, as it is printed in filings." wide>
          <ListBox key={`aliases-${key}`} id={id("aliases")} values={field.aliases} disabled={readOnly} onChange={(aliases) => patch({ aliases })} />
        </Row>
        {field.data_type === "enum" ? (
          <Row htmlFor={id("allowed")} label="Allowed values" hint="Comma-separated." wide>
            <ListBox key={`allowed-${key}`} id={id("allowed")} separator="," values={field.allowed_values} disabled={readOnly} onChange={(allowed_values) => patch({ allowed_values })} />
          </Row>
        ) : null}
        <Row htmlFor={id("min")} label="Minimum">
          <NumberBox key={`min-${key}`} id={id("min")} value={rules.min} disabled={readOnly} onChange={(v) => setRule("min", v)} />
        </Row>
        <Row htmlFor={id("max")} label="Maximum">
          <NumberBox key={`max-${key}`} id={id("max")} value={rules.max} disabled={readOnly} onChange={(v) => setRule("max", v)} />
        </Row>
        <Row htmlFor={id("pattern")} label="Pattern" hint="A regular expression the value must match.">
          <input id={id("pattern")} className="input data" value={typeof rules.pattern === "string" ? rules.pattern : ""} onChange={(e) => setRule("pattern", e.target.value)} />
        </Row>
        <Row label="Sign">
          <label className="flex items-center" style={{ gap: "var(--sp-2)", fontSize: "var(--text-sm)" }}>
            <input type="checkbox" checked={rules.non_negative === true} onChange={(e) => setRule("non_negative", e.target.checked)} />
            Never negative
          </label>
        </Row>
        <Row htmlFor={id("origin")} label="Origin">
          <select id={id("origin")} className="input" value={field.origin}
            onChange={(e) => patch(e.target.value === "derived"
              ? { origin: "derived", derivation: derivation ?? { method: "sum", inputs: [] } }
              : { origin: "extracted", derivation: null })}>
            <option value="extracted">Read from the Report</option>
            <option value="derived">Computed from other Fields</option>
          </select>
        </Row>
        {field.origin === "derived" ? (
          <>
            <Row htmlFor={id("method")} label="Formula">
              <select id={id("method")} className="input" value={derivation?.method ?? "sum"}
                onChange={(e) => patch({ derivation: { ...(derivation ?? {}), method: e.target.value } })}>
                <option value="sum">Sum of inputs</option>
                <option value="diff">First input minus the rest</option>
              </select>
            </Row>
            <Row htmlFor={id("inputs")} label="Inputs" hint="Tags, comma-separated; prefix - to subtract in a sum." wide>
              <ListBox key={`inputs-${key}`} id={id("inputs")} separator="," values={derivationInputs(derivation)} disabled={readOnly}
                onChange={(tags) => patch({
                  derivation: {
                    method: derivation?.method ?? "sum",
                    inputs: tags.map((t) => (t.startsWith("-") ? { tag: t.slice(1), weight: -1 } : { tag: t, weight: 1 })),
                  },
                })} />
            </Row>
          </>
        ) : null}
      </fieldset>
    </div>
  );
}
