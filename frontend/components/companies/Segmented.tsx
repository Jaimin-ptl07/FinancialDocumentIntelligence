"use client";

import { cn } from "@/components/ui/cn";

/** A small either/or control: basis, units, a feed's source. Each option is
 *  a toggle button (`aria-pressed`) inside a labelled group. */
export function Segmented<T extends string>({
  label,
  value,
  onChange,
  options,
  hideLabel = false,
}: {
  label: string;
  value: T;
  onChange: (value: T) => void;
  options: readonly { value: T; label: string }[];
  hideLabel?: boolean;
}) {
  return (
    <div role="group" aria-label={label} className="flex items-center gap-2">
      {hideLabel ? null : (
        <span aria-hidden="true" className="text-xs text-fg-muted">
          {label}
        </span>
      )}
      <div className="flex rounded-md border border-line bg-surface-2 p-0.5">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            aria-pressed={value === o.value}
            onClick={() => onChange(o.value)}
            className={cn(
              "transition-ui focus-ring rounded-sm px-2.5 py-1 text-xs font-medium",
              value === o.value ? "bg-surface-1 text-fg shadow-sm" : "text-fg-muted hover:text-fg",
            )}
          >
            {o.label}
          </button>
        ))}
      </div>
    </div>
  );
}
