"use client";

/** A citation: the mark that says "this figure came from there" and opens
 *  its Evidence on the Report's page.
 *
 *  - `CitationChip` is the mark inside an answer. When the text prints the
 *    Claim's figure right before it, the figure and its source number are
 *    one chip ("₹2,67,021 crore [1]"), so a number and its source read as
 *    one thing. Its accessible name carries the figure and "source N".
 *  - `CitationMark` is the bare numbered mark, for a list of sources or a
 *    report paragraph. */

import { Check } from "lucide-react";

import { cn } from "@/components/ui";

const NUMBER =
  "tabular inline-flex h-4 min-w-4 items-center justify-center rounded-sm px-1 text-xs font-medium leading-none";

export function CitationMark({
  n,
  label,
  active,
  disabled,
  onOpen,
}: {
  n: number;
  label: string;
  active?: boolean;
  disabled?: boolean;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onOpen}
      disabled={disabled}
      aria-label={label}
      aria-pressed={active}
      className={cn(
        "focus-ring transition-ui mx-0.5 inline-flex cursor-pointer rounded-sm align-baseline disabled:cursor-default disabled:opacity-50",
      )}
    >
      <span
        className={cn(
          NUMBER,
          active ? "bg-accent text-accent-fg" : "bg-accent-subtle text-accent hover:bg-accent hover:text-accent-fg",
        )}
      >
        {n}
      </span>
    </button>
  );
}

export function CitationChip({
  n,
  figure,
  active,
  onOpen,
}: {
  n: number;
  /** The figure as the answer prints it, when the mark follows it. */
  figure?: string | null;
  active?: boolean;
  onOpen: () => void;
}) {
  const label = figure ? `${figure}, verified, source ${n}` : `Verified, source ${n}`;
  if (!figure) return <CitationMark n={n} label={label} active={active} onOpen={onOpen} />;
  return (
    <button
      type="button"
      onClick={onOpen}
      aria-label={label}
      aria-pressed={active}
      title={`Verified. Show source ${n}`}
      className={cn(
        "focus-ring transition-ui inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-sm border py-px pl-1 pr-0.5 align-baseline font-medium text-fg",
        active ? "border-accent bg-accent-subtle" : "border-line bg-surface-1 hover:border-line-strong hover:bg-surface-2",
      )}
    >
      <Check aria-hidden="true" className="size-3 text-verified" />
      <span className="tabular">{figure}</span>
      <span className={cn(NUMBER, active ? "bg-accent text-accent-fg" : "bg-accent-subtle text-accent")}>{n}</span>
    </button>
  );
}
