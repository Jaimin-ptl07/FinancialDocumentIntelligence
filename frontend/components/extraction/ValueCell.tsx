"use client";

/** One Extracted value in the results grid (S9, #38). Confidence is ink
 *  density, as everywhere; a value waiting for review carries the flag's
 *  underline; reviewing it -- accept, or correct -- happens in place, and
 *  the value as read stays visible beside a correction, so the review is
 *  auditable at a glance. Review is optimistic: the grid shows the decision
 *  at once and rolls back if the API refuses it. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import type { ExtractedValue, ResultTable } from "@/lib/api/schema";
import { reviewValue } from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { formatValue, statusOf } from "@/lib/extraction";
import { inkOpacity } from "@/lib/format";
import { RefMark } from "@/components/data/RefMark";

export function ValueCell({
  value,
  docId,
  label,
  target,
  active,
  onOpen,
}: {
  value: ExtractedValue;
  docId: string;
  label: string;
  target: EvidenceTarget | null;
  active: boolean;
  onOpen: (t: EvidenceTarget) => void;
}) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const status = statusOf(value.status);
  const corrected = value.status === "corrected";

  const review = useMutation({
    mutationFn: (v: { action: "accepted" | "corrected"; value?: unknown }) =>
      reviewValue(value.read_id!, { action: v.action, value: v.value, note: "" }),
    onMutate: async (v) => {
      const key = ["report-values", docId];
      await queryClient.cancelQueries({ queryKey: key });
      const snapshots = queryClient.getQueriesData<ResultTable>({ queryKey: key });
      queryClient.setQueriesData<ResultTable>({ queryKey: key }, (old) =>
        old
          ? {
              ...old,
              rows: old.rows.map((row) => ({
                ...row,
                values: row.values.map((x) =>
                  x.read_id === value.read_id
                    ? { ...x, status: v.action, value: v.action === "corrected" ? v.value : x.value }
                    : x,
                ),
              })),
            }
          : old,
      );
      return { snapshots };
    },
    onError: (_e, _v, context) => {
      context?.snapshots.forEach(([key, data]) => queryClient.setQueryData(key, data));
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ["report-values", docId] }),
  });

  const parse = (text: string): unknown => {
    const n = Number(text.replace(/,/g, ""));
    return text.trim() !== "" && Number.isFinite(n) ? n : text;
  };

  return (
    <div style={{ display: "inline-flex", flexDirection: "column", alignItems: "flex-end", gap: 2 }}>
      <span className="flex items-baseline" style={{ gap: "var(--sp-1)" }}>
        <span
          className="data"
          title={status.label}
          style={{
            opacity: value.confidence !== null && value.confidence !== undefined ? inkOpacity(value.confidence) : 1,
            borderBottom: status.review ? "1.5px dotted var(--flag)" : undefined,
            fontWeight: value.status === "accepted" || corrected ? 600 : 400,
            color: status.read ? "var(--ink)" : "var(--ink-faint)",
          }}
        >
          {status.read || corrected ? formatValue(value.value) : status.label}
        </span>
        {target ? <RefMark page={target.page ?? null} active={active} label={`Show ${label} on its page`} onClick={() => onOpen(target)} /> : null}
      </span>
      {corrected ? (
        <span className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>
          as read: {formatValue(value.value_as_read)}
        </span>
      ) : null}
      {status.review || value.status === "extracted" ? (
        <span className="sr-only">{status.label}</span>
      ) : (
        <span style={{ fontSize: "var(--text-2xs)", color: "var(--ink-faint)" }}>{status.label}</span>
      )}
      {value.read_id && status.review && !editing ? (
        <span className="flex" style={{ gap: 2 }}>
          <button type="button" className="btn" style={{ padding: "0 var(--sp-1)", fontSize: "var(--text-2xs)" }}
            disabled={review.isPending} onClick={() => review.mutate({ action: "accepted" })}
            aria-label={`Accept ${label}`}>
            Accept
          </button>
          <button type="button" className="btn" style={{ padding: "0 var(--sp-1)", fontSize: "var(--text-2xs)" }}
            onClick={() => {
              setDraft(value.value === null || value.value === undefined ? "" : String(formatValue(value.value)).replace(/,/g, ""));
              setEditing(true);
            }}
            aria-label={`Correct ${label}`}>
            Correct
          </button>
        </span>
      ) : null}
      {editing ? (
        <form className="flex" style={{ gap: 2 }}
          onSubmit={(e) => {
            e.preventDefault();
            review.mutate({ action: "corrected", value: parse(draft) });
            setEditing(false);
          }}>
          <label className="sr-only" htmlFor={`correct-${value.read_id}`}>Corrected value for {label}</label>
          <input id={`correct-${value.read_id}`} className="input data" value={draft} autoFocus
            onChange={(e) => setDraft(e.target.value)} style={{ width: "10ch", padding: "0 var(--sp-1)" }} />
          <button type="submit" className="btn btn-primary" style={{ padding: "0 var(--sp-1)", fontSize: "var(--text-2xs)" }}>Save</button>
          <button type="button" className="btn" style={{ padding: "0 var(--sp-1)", fontSize: "var(--text-2xs)" }} onClick={() => setEditing(false)}>Cancel</button>
        </form>
      ) : null}
      {value.problems.length ? (
        <span style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)", maxWidth: "24ch", textAlign: "right" }}>
          {value.problems.join("; ")}
        </span>
      ) : null}
      {review.isError ? (
        <span role="alert" style={{ fontSize: "var(--text-2xs)" }}>{(review.error as Error).message}</span>
      ) : null}
    </div>
  );
}
