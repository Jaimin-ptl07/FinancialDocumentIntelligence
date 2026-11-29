"use client";

/** Choose files by dropping them or by browsing. The drop zone is a <label>
 *  for a visually hidden native <input type="file">, so the whole zone is a
 *  click target, the keyboard reaches the real input, and drag-and-drop is
 *  layered on top: both paths end in the same `accept` filter and the same
 *  `onFiles`. A file the filter refuses is said so, not silently dropped. */

import type { DragEvent, ReactNode } from "react";
import { useId, useState } from "react";

import { formatBytes } from "@/lib/format";

/** Does `file` satisfy an `accept` list (".pdf", "application/pdf",
 *  "image/*")? An empty list accepts anything. */
export function accepts(file: File, accept: string | undefined): boolean {
  if (!accept) return true;
  const name = file.name.toLowerCase();
  const type = file.type.toLowerCase();
  return accept
    .split(",")
    .map((a) => a.trim().toLowerCase())
    .filter(Boolean)
    .some((rule) =>
      rule.startsWith(".")
        ? name.endsWith(rule)
        : rule.endsWith("/*")
          ? type.startsWith(rule.slice(0, -1))
          : type === rule,
    );
}

export function FileDrop({
  label,
  accept,
  multiple = false,
  files,
  onFiles,
  hint,
  disabled = false,
}: {
  /** The input's accessible name, e.g. "Annual report PDF". */
  label: string;
  accept?: string;
  multiple?: boolean;
  /** The current choice, shown in the zone. */
  files: File[];
  onFiles: (files: File[]) => void;
  hint?: ReactNode;
  disabled?: boolean;
}) {
  const id = useId();
  const [active, setActive] = useState(false);
  const [refused, setRefused] = useState<string[]>([]);

  const take = (list: FileList | null | undefined) => {
    const all = Array.from(list ?? []);
    const chosen = all.filter((f) => accepts(f, accept));
    setRefused(all.filter((f) => !accepts(f, accept)).map((f) => f.name));
    const kept = multiple ? chosen : chosen.slice(0, 1);
    if (kept.length > 0) onFiles(kept);
  };

  const over = (e: DragEvent<HTMLLabelElement>) => {
    e.preventDefault();
    if (!disabled) setActive(true);
  };

  return (
    <div>
      <label
        htmlFor={id}
        className="ui-filedrop"
        data-active={active}
        onDragOver={over}
        onDragEnter={over}
        onDragLeave={(e) => {
          e.preventDefault();
          setActive(false);
        }}
        onDrop={(e) => {
          e.preventDefault();
          setActive(false);
          if (!disabled) take(e.dataTransfer.files);
        }}
        style={disabled ? { opacity: 0.45, cursor: "not-allowed" } : undefined}
      >
        <div className="data" aria-hidden="true" style={{ fontSize: "var(--text-lg)", marginBottom: "var(--sp-2)" }}>
          {active ? "↓" : "⇪"}
        </div>
        <div style={{ fontSize: "var(--text-sm)", marginBottom: "var(--sp-1)" }}>
          {files.length > 0 ? (
            <span className="data">
              {files.map((f) => `${f.name} · ${formatBytes(f.size)}`).join(", ")}
            </span>
          ) : (
            <>Drop {multiple ? "files" : "a file"} here, or click to browse</>
          )}
        </div>
        {hint ? <div style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>{hint}</div> : null}
        <input
          id={id}
          type="file"
          className="visually-hidden"
          accept={accept}
          multiple={multiple}
          disabled={disabled}
          aria-label={label}
          onChange={(e) => {
            take(e.target.files);
            // Choosing the same file again must still fire onChange.
            e.target.value = "";
          }}
        />
      </label>
      {refused.length > 0 ? (
        <p role="alert" className="field-error">
          Not accepted ({accept}): {refused.join(", ")}
        </p>
      ) : null}
    </div>
  );
}
