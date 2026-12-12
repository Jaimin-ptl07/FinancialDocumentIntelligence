"use client";

/** The left rail of the schema editor: sections (a named retrieval group, or
 *  a statement) and their Fields, searchable by label, tag or alias. When
 *  editable, a Field can be dragged onto another to move it there; the
 *  Field editor's Move up / Move down do the same from the keyboard.
 *
 *  Ported from the legacy `components/schema/ModuleTree` (#82 left it for
 *  #86) onto `/api/v1` Fields: modules -> sections, units -> groups. */

import { CircleAlert } from "lucide-react";
import { useState } from "react";

import type { SchemaField, SchemaGroup } from "@/lib/api/schema";
import { buildTree, filterTree } from "@/lib/schemaDraft";
import { cn } from "@/components/ui/cn";

const EMPTY = "px-4 py-6 text-sm text-fg-muted";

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
    return <p className={EMPTY}>No Fields yet.</p>;
  }
  if (visible.length === 0) {
    return <p className={EMPTY}>No Field answers to that label, tag or alias.</p>;
  }

  return (
    <nav aria-label="Fields by section" className="pb-2">
      {visible.map((section) => (
        <section key={section.key} className="border-b border-line last:border-b-0">
          <h3 className="flex items-baseline justify-between gap-2 px-3 pb-1 pt-3 text-xs font-medium text-fg-muted">
            <span className="truncate">{section.title}</span>
            <span className="tabular text-fg-subtle">{section.fields.length}</span>
          </h3>
          <ul className="pb-1">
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
                  className={cn("px-1", dragging === field.field_id && "opacity-50")}
                >
                  <button
                    type="button"
                    aria-current={active ? "true" : undefined}
                    onClick={() => onSelect(field.field_id)}
                    className={cn(
                      "transition-ui focus-ring flex h-7 w-full items-center gap-2 rounded-md px-2 text-left text-sm",
                      active ? "bg-accent-subtle font-medium text-fg" : "text-fg-muted hover:bg-surface-2 hover:text-fg",
                    )}
                  >
                    <span className="min-w-0 flex-1 truncate">{field.name}</span>
                    {field.tag ? <span className="shrink-0 font-mono text-xs text-fg-subtle">{field.tag}</span> : null}
                    {flaggedHere ? (
                      <span title="Has a validation error" className="shrink-0 text-negative">
                        <CircleAlert aria-hidden="true" className="size-3.5" />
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
