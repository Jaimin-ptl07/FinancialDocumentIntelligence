"use client";

/** What the list of Batches and a Batch's own page share. */

import { Button } from "@/components/ui/Button";
import { type PillTone, StatusPill } from "@/components/ui/StatusPill";
import type { Batch } from "@/lib/api/schema";
import { PAGE_SIZE, wordsOf } from "@/lib/batches";

// A table whose rows are small cards on a phone, as a Company's Reports are.
export const WIDE = "max-md:hidden";
export const TH = "whitespace-nowrap px-3 py-2 text-left text-xs font-medium text-fg-muted";
export const TD = "px-3 py-2.5 align-top text-sm text-fg";

const STATUS: Record<Batch["status"], { label: string; tone: PillTone }> = {
  draft: { label: "Draft", tone: "neutral" },
  running: { label: "Running", tone: "running" },
  paused: { label: "Paused", tone: "pending" },
  finished: { label: "Finished", tone: "positive" },
};

type Standing = Pick<Batch, "status" | "pause_reason">;
export const atLimit = (b: Standing) => b.status === "paused" && b.pause_reason === "spending_limit";

const standing = (b: Standing) =>
  atLimit(b) ? ({ label: "Paused: spending limit reached", tone: "warning" } as const) : STATUS[b.status];

export const statusWords = (b: Standing) => standing(b).label;

export function BatchStatus({ batch }: { batch: Standing }) {
  const { label, tone } = standing(batch);
  return <StatusPill tone={tone}>{label}</StatusPill>;
}

export const reportsWord = (n: number) => `${n.toLocaleString("en-IN")} Report${n === 1 ? "" : "s"}`;

/** Why a change did not go through. `maybe`: what may have happened all the same. */
export const problemText = (error: unknown, maybe: string) =>
  wordsOf(error) ?? `No answer came, so ${maybe}. It is safe to press again.`;

export function Pager({ offset, total, onTurn }: { offset: number; total: number; onTurn: (offset: number) => void }) {
  if (total <= PAGE_SIZE) return null;
  return (
    <nav aria-label="Pages" className="flex flex-wrap items-center gap-2 text-sm text-fg-muted">
      <span className="tabular">{`${offset + 1} to ${Math.min(offset + PAGE_SIZE, total)} of ${total}`}</span>
      <Button size="sm" disabled={offset === 0} onClick={() => onTurn(Math.max(0, offset - PAGE_SIZE))}>Previous</Button>
      <Button size="sm" disabled={offset + PAGE_SIZE >= total} onClick={() => onTurn(offset + PAGE_SIZE)}>Next</Button>
    </nav>
  );
}
