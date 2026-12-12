"use client";

/** The centre of the schema editor: one Field's definition -- label, tag,
 *  data type, unit, periods, statement, group (and so its basis), required,
 *  how to read it, aliases, validation rules and, for a derived Field, its
 *  formula. Controlled: every change goes to `onChange` and stays local
 *  until the draft is saved. `readOnly` shows the same form, disabled.
 *
 *  Ported from the legacy `components/schema/FieldEditor` (#82 left it for
 *  #86) onto `/api/v1` Fields. */

import { ArrowDown, ArrowUp, Trash2 } from "lucide-react";
import type { ReactNode } from "react";
import { useId, useState } from "react";

import type { SchemaField, SchemaGroup, ValidationIssue } from "@/lib/api/schema";
import { DATA_TYPES, STATEMENT_LABELS, sectionOf } from "@/lib/schemaDraft";
import { Button, IconButton, Input, Select, Tooltip } from "@/components/ui";
import { Check, Group, TextArea } from "./controls";

type Derivation = { method?: string; inputs?: (string | { tag?: string; weight?: number })[] };

/** One titled block of the form: a short heading over a grid of controls. */
function Section({ title, children }: { title: string; children: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="border-t border-line pt-4 first:border-t-0 first:pt-0">
      <h3 id={id} className="mb-3 text-sm font-semibold text-fg">
        {title}
      </h3>
      <div className="grid grid-cols-1 gap-x-4 gap-y-3 md:grid-cols-2 xl:grid-cols-4">{children}</div>
    </section>
  );
}

const WIDE = "md:col-span-2 xl:col-span-4";
const HALF = "md:col-span-2";

/** A list edited as text, one entry per line (or comma-separated). The box
 *  keeps the raw text and normalises only on the way out, so the newline
 *  being typed is not swallowed. Keyed on the Field by its parent. */
function ListBox({ label, hint, values, onChange, rows = 3, separator = "\n", disabled, mono = false }: {
  label: string; hint?: string; values: string[]; onChange: (next: string[]) => void; rows?: number;
  separator?: "\n" | ","; disabled?: boolean; mono?: boolean;
}) {
  const [text, setText] = useState(() => values.join(separator === "," ? ", " : "\n"));
  const parse = (raw: string) => raw.split(separator === "," ? /[,\n]/ : "\n").map((v) => v.trim()).filter(Boolean);
  const change = (raw: string) => {
    setText(raw);
    onChange(parse(raw));
  };
  return separator === "," ? (
    <Input label={label} hint={hint} className={mono ? "data" : undefined} value={text} disabled={disabled} onChange={(e) => change(e.target.value)} />
  ) : (
    <TextArea label={label} hint={hint} rows={rows} value={text} disabled={disabled} onChange={(e) => change(e.target.value)} />
  );
}

/** A number kept as typed: a half-typed "-" is not thrown away. Blank
 *  removes the rule. */
function NumberBox({ label, value, onChange, disabled }: {
  label: string; value: unknown; onChange: (next: number | null) => void; disabled?: boolean;
}) {
  const [text, setText] = useState(() => (typeof value === "number" ? String(value) : ""));
  return (
    <Input label={label} className="tabular" inputMode="decimal" value={text} disabled={disabled}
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
  const key = field.field_id;

  return (
    <div className="flex flex-col gap-5">
      <header className="flex flex-col gap-3">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="truncate text-lg font-semibold text-fg">{field.name || "Untitled Field"}</h2>
            <p className="mt-1 flex flex-wrap items-center gap-x-2 text-xs text-fg-muted">
              <span className="font-mono">{field.tag ?? field.field_id}</span>
              <span>
                Read in {section.title}
                {section.basis ? ` (basis: ${section.basis})` : ""}
              </span>
            </p>
          </div>
          {!readOnly ? (
            <div className="flex shrink-0 items-center gap-1">
              {onNudge ? (
                <>
                  <Tooltip content="Move up">
                    <IconButton label="Move up" size="sm" onClick={() => onNudge(-1)}>
                      <ArrowUp aria-hidden="true" className="size-3.5" />
                    </IconButton>
                  </Tooltip>
                  <Tooltip content="Move down">
                    <IconButton label="Move down" size="sm" onClick={() => onNudge(1)}>
                      <ArrowDown aria-hidden="true" className="size-3.5" />
                    </IconButton>
                  </Tooltip>
                </>
              ) : null}
              {onRemove ? (
                <Button size="sm" variant="danger" onClick={onRemove}>
                  <Trash2 aria-hidden="true" className="size-3.5" />
                  Remove Field
                </Button>
              ) : null}
            </div>
          ) : null}
        </div>
        {issues.length ? (
          <ul aria-label="Problems with this Field" className="flex flex-col gap-1 rounded-md border border-negative-line bg-negative-subtle px-3 py-2 text-sm text-fg">
            {issues.map((i, n) => (
              <li key={n}>{i.message}</li>
            ))}
          </ul>
        ) : null}
      </header>

      <fieldset disabled={readOnly} aria-label={`Definition of ${field.name}`} className="m-0 flex min-w-0 flex-col gap-4 border-0 p-0">
        <Section title="Identity">
          <Input label="Label" value={field.name} onChange={(e) => patch({ name: e.target.value })} />
          <Input label="Concept tag" hint="The standard taxonomy's code, e.g. PATR." className="data" value={field.tag ?? ""}
            onChange={(e) => patch({ tag: e.target.value.trim() || null })} />
          <Select label="Data type" value={field.data_type} onChange={(e) => patch({ data_type: e.target.value })}
            options={DATA_TYPES.map((t) => ({ value: t, label: t[0].toUpperCase() + t.slice(1) }))} />
          <Input label="Unit" value={field.unit ?? ""} placeholder="e.g. INR crore" onChange={(e) => patch({ unit: e.target.value || null })} />
        </Section>

        <Section title="Where it is read">
          <Select label="Statement" value={field.statement ?? ""} onChange={(e) => patch({ statement: e.target.value || null })}
            options={[{ value: "", label: "None" }, ...Object.entries(STATEMENT_LABELS).map(([value, label]) => ({ value, label }))]} />
          <Select label="Group" hint="Fields in one group are retrieved together; the group sets the basis."
            value={field.group ?? ""} onChange={(e) => patch({ group: e.target.value || null })}
            options={[{ value: "", label: "Automatic" }, ...groups.map((g) => ({ value: g.key, label: g.title || g.key }))]} />
          <Group label="Periods">
            <div className="flex min-h-8 flex-wrap items-center gap-x-4 gap-y-1 whitespace-nowrap">
              {(["current", "prior"] as const).map((p) => (
                <Check key={p} checked={field.periods.includes(p)}
                  onChange={(e) => patch({ periods: e.target.checked ? [...field.periods.filter((x) => x !== p), p] : field.periods.filter((x) => x !== p) })}>
                  {p === "current" ? "Current year" : "Prior year"}
                </Check>
              ))}
            </div>
          </Group>
          <Group label="Required">
            <Check className="h-8" checked={field.required} onChange={(e) => patch({ required: e.target.checked })}>
              A missing value needs review
            </Check>
          </Group>
        </Section>

        <Section title="How to read it">
          <div className={HALF}>
            <TextArea label="Description" hint="What this figure is, in the filing's own terms." rows={3}
              value={field.description} onChange={(e) => patch({ description: e.target.value })} />
          </div>
          <div className={HALF}>
            <ListBox key={`aliases-${key}`} label="Aliases" hint="One wording per line, as it is printed in filings."
              values={field.aliases} disabled={readOnly} onChange={(aliases) => patch({ aliases })} />
          </div>
          <div className={WIDE}>
            <TextArea label="How to read it" hint="Sent to the model with the retrieved context. Blank uses the default." rows={4}
              value={field.instructions} onChange={(e) => patch({ instructions: e.target.value })} />
          </div>
          {field.data_type === "enum" ? (
            <div className={WIDE}>
              <ListBox key={`allowed-${key}`} label="Allowed values" hint="Comma-separated." separator=","
                values={field.allowed_values} disabled={readOnly} onChange={(allowed_values) => patch({ allowed_values })} />
            </div>
          ) : null}
        </Section>

        <Section title="Validation">
          <NumberBox key={`min-${key}`} label="Minimum" value={rules.min} disabled={readOnly} onChange={(v) => setRule("min", v)} />
          <NumberBox key={`max-${key}`} label="Maximum" value={rules.max} disabled={readOnly} onChange={(v) => setRule("max", v)} />
          <Input label="Pattern" hint="A regular expression the value must match." className="data"
            value={typeof rules.pattern === "string" ? rules.pattern : ""} onChange={(e) => setRule("pattern", e.target.value)} />
          <Group label="Sign">
            <Check className="h-8" checked={rules.non_negative === true} onChange={(e) => setRule("non_negative", e.target.checked)}>
              Never negative
            </Check>
          </Group>
        </Section>

        <Section title="Origin">
          <Select label="Origin" value={field.origin}
            onChange={(e) => patch(e.target.value === "derived"
              ? { origin: "derived", derivation: derivation ?? { method: "sum", inputs: [] } }
              : { origin: "extracted", derivation: null })}
            options={[{ value: "extracted", label: "Read from the Report" }, { value: "derived", label: "Computed from other Fields" }]} />
          {field.origin === "derived" ? (
            <>
              <Select label="Formula" value={derivation?.method ?? "sum"}
                onChange={(e) => patch({ derivation: { ...(derivation ?? {}), method: e.target.value } })}
                options={[{ value: "sum", label: "Sum of inputs" }, { value: "diff", label: "First input minus the rest" }]} />
              <div className={HALF}>
                <ListBox key={`inputs-${key}`} label="Inputs" hint="Tags, comma-separated; prefix - to subtract in a sum." separator="," mono
                  values={derivationInputs(derivation)} disabled={readOnly}
                  onChange={(tags) => patch({
                    derivation: {
                      method: derivation?.method ?? "sum",
                      inputs: tags.map((t) => (t.startsWith("-") ? { tag: t.slice(1), weight: -1 } : { tag: t, weight: 1 })),
                    },
                  })} />
              </div>
            </>
          ) : null}
        </Section>
      </fieldset>
    </div>
  );
}
