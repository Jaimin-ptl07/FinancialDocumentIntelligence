"use client";

/** A searchable picker: a button that names the choice and opens a filtered
 *  list. One value, or several with `multiple`.
 *
 *  The list filters itself by label and hint. For a list that lives on the
 *  server, pass `onSearch` and feed the results back through `options`; the
 *  built-in filter is then switched off. */

import { Check, ChevronsUpDown } from "lucide-react";
import { Command } from "cmdk";
import { type ReactNode, useId, useState } from "react";

import { cn } from "./cn";
import { Popover, PopoverContent, PopoverTrigger } from "./Popover";

export interface ComboboxOption {
  value: string;
  label: string;
  /** Secondary text on the right: a ticker, a code. */
  hint?: string;
  disabled?: boolean;
}

interface Shared {
  options: readonly ComboboxOption[];
  /** Names the control for assistive tech (and is the visible label when
   *  `showLabel`). */
  label: string;
  showLabel?: boolean;
  placeholder?: string;
  searchPlaceholder?: string;
  emptyText?: ReactNode;
  loading?: boolean;
  /** Called as the reader types; the caller filters `options` itself. */
  onSearch?: (query: string) => void;
  disabled?: boolean;
  className?: string;
}

export type ComboboxProps =
  | (Shared & { multiple?: false; value: string | null; onChange: (value: string | null) => void })
  | (Shared & { multiple: true; value: readonly string[]; onChange: (value: string[]) => void });

export function Combobox(props: ComboboxProps) {
  const {
    options,
    label,
    showLabel = false,
    placeholder = "Select",
    searchPlaceholder = "Search",
    emptyText = "Nothing matches.",
    loading = false,
    onSearch,
    disabled,
    className,
  } = props;
  const [open, setOpen] = useState(false);
  const id = useId();
  const chosen = new Set(props.multiple ? props.value : props.value ? [props.value] : []);
  const selected = options.filter((o) => chosen.has(o.value));

  const summary =
    selected.length === 0
      ? placeholder
      : selected.length <= 2
        ? selected.map((o) => o.label).join(", ")
        : `${selected[0].label} + ${selected.length - 1} more`;

  const pick = (value: string) => {
    if (props.multiple) {
      props.onChange(chosen.has(value) ? props.value.filter((v) => v !== value) : [...props.value, value]);
    } else {
      props.onChange(chosen.has(value) ? null : value);
      setOpen(false);
    }
  };

  return (
    <div className={className}>
      <label id={`${id}-label`} className={showLabel ? "mb-1 block text-xs font-medium text-fg-muted" : "sr-only"}>
        {label}
      </label>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <button
            type="button"
            role="combobox"
            aria-expanded={open}
            aria-controls={`${id}-list`}
            aria-labelledby={`${id}-label ${id}-value`}
            disabled={disabled}
            className={cn(
              "transition-ui focus-ring flex h-8 w-full items-center justify-between gap-2 rounded-md border border-line-strong bg-surface-1 px-3 text-sm",
              "hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-50",
              selected.length === 0 ? "text-fg-subtle" : "text-fg",
            )}
          >
            <span id={`${id}-value`} className="truncate">
              {summary}
            </span>
            <ChevronsUpDown aria-hidden="true" className="size-3.5 shrink-0 text-fg-muted" />
          </button>
        </PopoverTrigger>
        <PopoverContent className="w-(--radix-popover-trigger-width) min-w-56 p-0">
          <Command shouldFilter={!onSearch} label={label}>
            <Command.Input
              placeholder={searchPlaceholder}
              onValueChange={onSearch}
              className="h-9 w-full border-b border-line bg-transparent px-3 text-sm text-fg outline-none placeholder:text-fg-subtle"
            />
            <Command.List id={`${id}-list`} className="max-h-64 overflow-auto p-1">
              {loading ? (
                <Command.Loading>
                  <p className="px-2 py-3 text-sm text-fg-muted">Loading</p>
                </Command.Loading>
              ) : (
                <Command.Empty className="px-2 py-3 text-sm text-fg-muted">{emptyText}</Command.Empty>
              )}
              {options.map((o) => (
                <Command.Item
                  key={o.value}
                  value={o.value}
                  keywords={[o.label, o.hint ?? ""]}
                  disabled={o.disabled}
                  onSelect={() => pick(o.value)}
                  className="flex cursor-default select-none items-center gap-2 rounded-sm px-2 py-1.5 text-sm text-fg data-[disabled=true]:text-fg-subtle data-[selected=true]:bg-surface-2"
                >
                  <Check
                    aria-hidden="true"
                    className={cn("size-3.5 shrink-0 text-accent", chosen.has(o.value) ? "opacity-100" : "opacity-0")}
                  />
                  <span className="flex-1 truncate">{o.label}</span>
                  {o.hint ? <span className="font-mono text-xs text-fg-muted">{o.hint}</span> : null}
                  {chosen.has(o.value) ? <span className="sr-only">(selected)</span> : null}
                </Command.Item>
              ))}
            </Command.List>
          </Command>
        </PopoverContent>
      </Popover>
    </div>
  );
}
