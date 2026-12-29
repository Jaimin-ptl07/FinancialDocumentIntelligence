"use client";

/** One Extracted value in the results grid (S9, #38; #87). Confidence is
 *  ink density, as everywhere; a value waiting for review carries the flag's
 *  underline; reviewing it -- accept, correct or reject -- happens in place,
 *  and the value as read stays visible beside a correction, so the review is
 *  auditable at a glance. Review is optimistic: the grid shows the decision
 *  at once (in the query `cacheKey` names) and rolls back if the API
 *  refuses it. A value FDI completed because the model cut it off says so
 *  under it, with the model's own number (ADR-0030). A correction may need an approver first (ADR-0029): until then
 *  the value stays as it is, with the correction named under it.
 *  `reviewBlocked` turns review off -- a draft run's values are
 *  a dry run and are never reviewed (ADR-0023). */

import { type QueryKey, useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import type { ExtractedValue, ResultTable } from "@/lib/api/schema";
import { reviewValue } from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { formatValue, serverMessage, statusOf, wholeFigureNote } from "@/lib/extraction";
import { inkOpacity } from "@/lib/format";
import { RefMark } from "@/components/data/RefMark";
import { cn } from "@/components/ui/cn";

export function ValueCell({
  value,
  docId,
  label,
  target,
  active,
  onOpen,
  cacheKey,
  reviewBlocked = null,
  reviewAll = false,
}: {
  value: ExtractedValue;
  docId: string;
  label: string;
  target: EvidenceTarget | null;
  active: boolean;
  onOpen: (t: EvidenceTarget) => void;
  /** The cached ResultTable(s) this cell lives in. Default: the Report's
   *  values (`["report-values", docId]`). */
  cacheKey?: QueryKey;
  /** Why this value cannot be reviewed, if it cannot. */
  reviewBlocked?: string | null;
  /** Offer review on every read value, not only those waiting for it. */
  reviewAll?: boolean;
}) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const status = statusOf(value.status);
  const corrected = value.status === "corrected";
  const reviewed = value.status === "accepted" || corrected || value.status === "rejected";
  const correction = value.correction ?? null;
  const wholeFigure = wholeFigureNote(value);
  const canReview = Boolean(value.read_id) && !reviewBlocked && !reviewed && correction?.status !== "waiting"
    && (status.review || (reviewAll && value.status !== "derived"));

  const review = useMutation({
    mutationFn: (v: { action: "accepted" | "corrected" | "rejected"; value?: unknown }) =>
      reviewValue(value.read_id!, { action: v.action, value: v.value, note: "" }),
    onMutate: async (v) => {
      const key = cacheKey ?? ["report-values", docId];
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
                    ? {
                        ...x,
                        status: v.action,
                        value: v.action === "corrected" ? v.value : v.action === "rejected" ? null : x.value,
                      }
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
    onSettled: () => void queryClient.invalidateQueries({ queryKey: cacheKey ?? ["report-values", docId] }),
  });

  const parse = (text: string): unknown => {
    const n = Number(text.replace(/,/g, ""));
    return text.trim() !== "" && Number.isFinite(n) ? n : text;
  };

  const act = "transition-ui focus-ring rounded-sm border border-line-strong bg-surface-1 px-1.5 text-xs text-fg hover:bg-surface-2 disabled:text-fg-subtle";
  return (
    <div className="inline-flex flex-col items-end gap-0.5">
      <span className="flex items-baseline gap-1">
        <span
          title={status.label}
          className={cn(
            "tabular",
            status.read ? "text-fg" : "text-fg-subtle",
            (value.status === "accepted" || corrected) && "font-semibold",
            status.review && "underline decoration-warning decoration-dotted underline-offset-4",
          )}
          style={
            value.confidence !== null && value.confidence !== undefined ? { opacity: inkOpacity(value.confidence) } : undefined
          }
        >
          {status.read || corrected ? formatValue(value.value) : status.label}
        </span>
        {target ? <RefMark page={target.page ?? null} active={active} label={`Show ${label} on its page`} onClick={() => onOpen(target)} /> : null}
      </span>
      {corrected || value.status === "rejected" ? (
        <span className="tabular text-xs text-fg-muted">as read: {formatValue(value.value_as_read)}</span>
      ) : null}
      {value.status === "extracted" ? (
        <span className="sr-only">{status.label}</span>
      ) : status.review ? (
        <span className="text-xs text-warning">{status.label}</span>
      ) : (
        <span className="text-xs text-fg-subtle">{status.label}</span>
      )}
      {correction ? (
        <span className={cn("max-w-56 text-right text-xs", correction.status === "waiting" ? "text-fg-muted" : "text-negative")}>
          {correction.status === "waiting"
            ? `Correction to ${formatValue(correction.value)} is waiting for approval`
            : `Correction to ${formatValue(correction.value)} was refused${correction.reason ? `: ${correction.reason}` : ""}`}
        </span>
      ) : null}
      {canReview && !editing ? (
        // A value waiting for review shows its actions; any other value
        // offers them on the row's hover or on focus, so the grid stays calm.
        <span className={cn("flex gap-1", !status.review && "transition-ui opacity-0 focus-within:opacity-100 group-hover/row:opacity-100")}>
          <button type="button" className={act} disabled={review.isPending} onClick={() => review.mutate({ action: "accepted" })}
            aria-label={`Accept ${label}`}>
            Accept
          </button>
          <button type="button" className={act}
            onClick={() => {
              setDraft(value.value === null || value.value === undefined ? "" : String(formatValue(value.value)).replace(/,/g, ""));
              setEditing(true);
            }}
            aria-label={`Correct ${label}`}>
            Correct
          </button>
          <button type="button" className={act} disabled={review.isPending} onClick={() => review.mutate({ action: "rejected" })}
            aria-label={`Reject ${label}`}>
            Reject
          </button>
        </span>
      ) : null}
      {editing ? (
        <form className="flex items-center gap-1"
          onSubmit={(e) => {
            e.preventDefault();
            review.mutate({ action: "corrected", value: parse(draft) });
            setEditing(false);
          }}>
          <label className="sr-only" htmlFor={`correct-${value.read_id}`}>Corrected value for {label}</label>
          <input id={`correct-${value.read_id}`} value={draft} autoFocus onChange={(e) => setDraft(e.target.value)}
            className="tabular focus-ring h-6 w-28 rounded-sm border border-line-strong bg-surface-1 px-1.5 text-right text-xs text-fg" />
          <button type="submit" className="transition-ui focus-ring rounded-sm bg-accent px-1.5 text-xs font-medium text-accent-fg hover:bg-accent-hover">Save</button>
          <button type="button" className={act} onClick={() => setEditing(false)}>Cancel</button>
        </form>
      ) : null}
      {wholeFigure ? <span className="max-w-56 text-right text-xs text-fg-muted">{wholeFigure}</span> : null}
      {value.problems.length ? (
        <span className="max-w-56 text-right text-xs text-fg-muted">{value.problems.join("; ")}</span>
      ) : null}
      {review.isError ? (
        <span role="alert" className="max-w-56 text-right text-xs text-negative">{serverMessage(review.error) || "The review was not saved."}</span>
      ) : null}
    </div>
  );
}
