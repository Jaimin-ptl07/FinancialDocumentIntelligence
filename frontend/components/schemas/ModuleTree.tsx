"use client";

/** The left rail of the schema editor: sections (a named retrieval group, or
 *  a statement) and their Fields, searchable by label, tag or alias. When
 *  editable, a Field can be dragged onto another to move it there; the
 *  Field editor's Move up / Move down do the same from the keyboard.
 *
 *  Ported from the legacy `components/schema/ModuleTree` (#82 left it for
 *  #86) onto `/api/v1` Fields: modules -> sections, units -> groups. */

import { useState } from "react";

import type { SchemaField, SchemaGroup } from "@/lib/api/schema";
import { buildTree, filterTree } from "@/lib/schemaDraft";

const EMPTY = { padding: "var(--sp-6) var(--sp-4)", fontSize: "var(--text-sm)", color: "var(--ink-soft)" } as const;

export function ModuleTree({
  fields,
  groups,
  query,
  selected,
  onSelect,
  onMove,
  flagged,
}: {
  fields: SchemaField[];
  groups: SchemaGroup[];
  query: string;
  selected: string | null;
  onSelect: (fieldId: string) => void;
  /** Present => editable: drop `moving` just before `before`. */
  onMove?: (moving: string, before: string) => void;
  /** Field ids with a validation error, marked in the tree. */
  flagged?: Set<string>;
}) {
  const [dragging, setDragging] = useState<string | null>(null);
  const visible = filterTree(buildTree(fields, groups), query);

  if (fields.length === 0) {
    return <p style={EMPTY}>No Fields yet.</p>;
  }
  if (visible.length === 0) {
    return <p style={EMPTY}>No Field answers to that label, tag or alias.</p>;
  }

  return (
    <nav aria-label="Fields by section" style={{ paddingBottom: "var(--sp-4)" }}>
      {visible.map((section) => (
        <section key={section.key} style={{ borderBottom: "1px solid var(--rule-soft)" }}>
          <h3
            className="eyebrow"
            style={{
              display: "flex",
              alignItems: "baseline",
              justifyContent: "space-between",
              gap: "var(--sp-2)",
              padding: "var(--sp-3) var(--sp-4) var(--sp-2)",
              color: "var(--ink)",
              letterSpacing: "0.08em",
            }}
          >
            <span>{section.title}</span>
            <span className="data" style={{ color: "var(--ink-faint)" }}>
              {section.fields.length}
            </span>
          </h3>
          <ul>
            {section.fields.map((field) => {
              const active = field.field_id === selected;
              const flaggedHere = flagged?.has(field.field_id);
              return (
                <li
                  key={field.field_id}
                  draggable={Boolean(onMove)}
                  onDragStart={(e) => {
                    setDragging(field.field_id);
                    e.dataTransfer.effectAllowed = "move";
                  }}
                  onDragEnd={() => setDragging(null)}
                  onDragOver={(e) => {
                    if (onMove && dragging) e.preventDefault();
                  }}
                  onDrop={(e) => {
                    e.preventDefault();
                    if (onMove && dragging) onMove(dragging, field.field_id);
                    setDragging(null);
                  }}
                  style={{ opacity: dragging === field.field_id ? 0.5 : 1 }}
                >
                  <button
                    type="button"
                    aria-current={active ? "true" : undefined}
                    onClick={() => onSelect(field.field_id)}
                    className="w-full text-left hover:bg-surface-2 focus-visible:bg-surface-2"
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: "var(--sp-2)",
                      padding: "var(--sp-1) var(--sp-4) var(--sp-1) var(--sp-5)",
                      fontSize: "var(--text-sm)",
                      fontWeight: active ? 600 : 400,
                      color: active ? "var(--ink)" : "var(--ink-soft)",
                      background: active ? "var(--leaf-2)" : "transparent",
                      /* The active mark is ink, never --tether: the tether
                         is spent entirely on provenance. */
                      boxShadow: active ? "inset 2px 0 0 0 var(--ink)" : "inset 2px 0 0 0 transparent",
                    }}
                  >
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", flex: 1 }}>{field.name}</span>
                    {field.tag ? (
                      <span className="data" style={{ fontSize: "var(--text-xs)", color: "var(--ink-faint)" }}>
                        {field.tag}
                      </span>
                    ) : null}
                    {flaggedHere ? (
                      <span className="ui-status" data-state="failed" title="Has a validation error">
                        <span aria-hidden="true">✕</span>
                        <span className="sr-only">has an error</span>
                      </span>
                    ) : null}
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </nav>
  );
}
