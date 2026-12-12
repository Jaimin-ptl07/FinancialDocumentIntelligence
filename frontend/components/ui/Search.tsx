"use client";

import { Search as SearchIcon, X } from "lucide-react";
import { type InputHTMLAttributes, type Ref, useId } from "react";

import { cn } from "./cn";
import { Shortcut } from "./Kbd";

export interface SearchProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "onChange" | "value" | "type"> {
  value: string;
  onChange: (value: string) => void;
  /** Names the field for assistive tech; it has no visible label. */
  label: string;
  /** Keys that focus this field, shown while it is empty (e.g. `["/"]`). */
  shortcut?: readonly string[];
  ref?: Ref<HTMLInputElement>;
}

/** A search field: an icon, the text, and a clear button once there is
 *  something to clear. Escape clears it too. */
export function Search({ value, onChange, label, shortcut, className, id, ref, onKeyDown, ...rest }: SearchProps) {
  const generated = useId();
  const inputId = id ?? generated;
  return (
    <div className={cn("relative", className)}>
      <label htmlFor={inputId} className="sr-only">
        {label}
      </label>
      <SearchIcon aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-fg-subtle" />
      <input
        ref={ref}
        id={inputId}
        type="search"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape" && value) {
            e.stopPropagation();
            onChange("");
          }
          onKeyDown?.(e);
        }}
        className={cn(
          "transition-ui h-8 w-full rounded-md border border-line-strong bg-surface-1 pl-8 pr-8 text-sm text-fg",
          "placeholder:text-fg-subtle focus:border-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus",
          "[&::-webkit-search-cancel-button]:appearance-none",
        )}
        {...rest}
      />
      <span className="absolute right-1.5 top-1/2 flex -translate-y-1/2 items-center">
        {value ? (
          <button
            type="button"
            aria-label="Clear search"
            onClick={() => onChange("")}
            className="transition-ui focus-ring inline-flex size-5 items-center justify-center rounded-sm text-fg-muted hover:bg-surface-2 hover:text-fg"
          >
            <X aria-hidden="true" className="size-3.5" />
          </button>
        ) : shortcut ? (
          <Shortcut keys={shortcut} />
        ) : null}
      </span>
    </div>
  );
}
