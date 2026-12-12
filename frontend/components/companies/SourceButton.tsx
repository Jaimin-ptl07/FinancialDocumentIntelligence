"use client";

import { FileSearch } from "lucide-react";

import { cn } from "@/components/ui/cn";

/** The link from a figure to its Evidence: a small chip naming the page it
 *  was read from. `label` says which figure, for a screen reader. */
export function SourceButton({
  page,
  label,
  active = false,
  onClick,
  className,
}: {
  /** Null when the page is not known yet: the chip still opens the source. */
  page: number | null | undefined;
  label: string;
  active?: boolean;
  onClick: () => void;
  className?: string;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={active}
      title={label}
      onClick={onClick}
      className={cn(
        "transition-ui focus-ring tabular inline-flex h-5 shrink-0 items-center gap-1 whitespace-nowrap rounded-sm border px-1.5 text-xs font-medium",
        active
          ? "border-accent bg-accent-subtle text-accent"
          : "border-line text-accent hover:border-accent hover:bg-accent-subtle",
        className,
      )}
    >
      <FileSearch aria-hidden="true" className="size-3" />
      {page ? `p. ${page}` : "Source"}
    </button>
  );
}
