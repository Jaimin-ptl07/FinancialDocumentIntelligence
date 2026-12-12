"use client";

/** What a question is about (UX3, #84; restyled for ADR-0028): which
 *  Companies (none means every Report FDI holds), which Fiscal years, and
 *  which basis. A button names the scope; it opens a small panel to change
 *  it. Controlled: the parent decides what a change does (remember it for a
 *  new Conversation, or PATCH an existing one).
 *
 *  Companies are the Conversation's own scope (`company_ids`); Fiscal years
 *  and basis go with each question (`MessageIn.context`). The API has no
 *  Report-level scope, so the picker does not offer one. */

import { useQuery } from "@tanstack/react-query";
import { Check, ChevronDown, Crosshair, X } from "lucide-react";
import { useId, useState } from "react";

import type { Basis } from "@/lib/api/schema";
import { listCompanies } from "@/lib/api/v1client";
import { Button, Popover, PopoverContent, PopoverTrigger, Search, Skeleton, cn } from "@/components/ui";

export interface ScopeCompany {
  company_id: string;
  name: string;
}

/** The part of the scope that travels with each question. */
export interface ScopeContext {
  basis: Basis | null;
  fiscalYears: string[];
}

export const EMPTY_CONTEXT: ScopeContext = { basis: null, fiscalYears: [] };

export const MAX_SCOPE = 10;
export const MAX_YEARS = 10;

export function scopeLabel(scope: readonly ScopeCompany[]): string {
  if (scope.length === 0) return "All companies";
  if (scope.length === 1) return scope[0].name;
  if (scope.length === 2) return `${scope[0].name} + ${scope[1].name}`;
  return `${scope[0].name} + ${scope.length - 1} more`;
}

const yearsLabel = (years: readonly string[]): string | null => {
  if (years.length === 0) return null;
  const sorted = [...years].sort();
  if (sorted.length <= 2) return sorted.join(", ");
  return `${sorted[0]} to ${sorted[sorted.length - 1]}`;
};

/** The whole scope in a few words: "ACME, FY2023-24 to FY2025-26, consolidated". */
export function scopeSummary(scope: readonly ScopeCompany[], context: ScopeContext = EMPTY_CONTEXT): string {
  return [scopeLabel(scope), yearsLabel(context.fiscalYears), context.basis].filter(Boolean).join(", ");
}

/** The scope as `MessageIn.context`; undefined when nothing narrows it, so
 *  an unscoped question is sent exactly as before. */
export function messageContext(context: ScopeContext) {
  if (!context.basis && context.fiscalYears.length === 0) return undefined;
  return {
    ...(context.basis ? { basis: context.basis } : {}),
    ...(context.fiscalYears.length ? { fiscal_years: [...context.fiscalYears].sort() } : {}),
  };
}

const BASES: { value: Basis | null; label: string }[] = [
  { value: null, label: "Any" },
  { value: "consolidated", label: "Consolidated" },
  { value: "standalone", label: "Standalone" },
];

const CHOICE =
  "transition-ui focus-ring inline-flex h-7 cursor-pointer items-center gap-1 rounded-md border px-2 text-xs font-medium";
const CHOICE_ON = "border-accent bg-accent-subtle text-accent";
const CHOICE_OFF = "border-line bg-surface-1 text-fg-muted hover:border-line-strong hover:text-fg";

export function ScopePicker({
  value,
  onChange,
  context = EMPTY_CONTEXT,
  onContextChange,
  fiscalYears = [],
  disabled,
  variant = "chip",
  open: controlledOpen,
  onOpenChange,
}: {
  value: readonly ScopeCompany[];
  onChange: (next: ScopeCompany[]) => void;
  context?: ScopeContext;
  /** Absent: Fiscal years and basis are not offered. */
  onContextChange?: (next: ScopeContext) => void;
  /** The Fiscal years on file for the scope, newest first. */
  fiscalYears?: readonly string[];
  disabled?: boolean;
  /** `chip` sits in the composer's bar; `field` is the hero's wide control. */
  variant?: "chip" | "field";
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const [innerOpen, setInnerOpen] = useState(false);
  const open = controlledOpen ?? innerOpen;
  const setOpen = (next: boolean) => {
    setInnerOpen(next);
    onOpenChange?.(next);
  };
  const [query, setQuery] = useState("");
  const base = useId();
  const companies = useQuery({
    queryKey: ["companies", "scope", query.trim()],
    queryFn: () => listCompanies(query),
    enabled: open,
  });

  const chosen = new Set(value.map((c) => c.company_id));
  const toggle = (c: ScopeCompany) =>
    onChange(
      chosen.has(c.company_id)
        ? value.filter((x) => x.company_id !== c.company_id)
        : value.length >= MAX_SCOPE
          ? [...value]
          : [...value, c],
    );
  const years = new Set(context.fiscalYears);
  const toggleYear = (fy: string) =>
    onContextChange?.({
      ...context,
      fiscalYears: years.has(fy)
        ? context.fiscalYears.filter((y) => y !== fy)
        : years.size >= MAX_YEARS
          ? context.fiscalYears
          : [...context.fiscalYears, fy],
    });
  // A chosen year stays offered even when the options no longer list it.
  const yearOptions = [...new Set([...fiscalYears, ...context.fiscalYears])].sort().reverse();
  const summary = scopeSummary(value, context);
  const list = companies.data?.companies ?? [];

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        {variant === "field" ? (
          <button
            type="button"
            disabled={disabled}
            aria-label={`Scope: ${summary}`}
            className="focus-ring transition-ui flex w-full cursor-pointer items-center gap-2 rounded-md border border-line bg-surface-2 px-3 py-2 text-left text-sm hover:border-line-strong disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Crosshair aria-hidden="true" className="size-4 shrink-0 text-fg-muted" />
            <span className="shrink-0 text-fg-muted">Scope</span>
            <span className="min-w-0 flex-1 truncate font-medium text-fg">{summary}</span>
            <span aria-hidden="true" className="shrink-0 text-xs font-medium text-accent">
              Change
            </span>
            <ChevronDown aria-hidden="true" className="size-4 shrink-0 text-fg-muted" />
          </button>
        ) : (
          <Button size="sm" disabled={disabled} className="min-w-0 max-w-full shrink">
            <Crosshair aria-hidden="true" className="size-3.5 text-fg-muted" />
            <span className="sr-only">Scope: </span>
            <span className="truncate">{summary}</span>
            <ChevronDown aria-hidden="true" className="size-3.5 text-fg-muted" />
          </Button>
        )}
      </PopoverTrigger>
      <PopoverContent aria-label="Research scope" className="flex w-80 flex-col">
        <div className="flex flex-col gap-2 p-3">
          <p id={`${base}-companies`} className="text-xs font-medium text-fg-muted">
            Companies
          </p>
          <Search value={query} onChange={setQuery} label="Find a company" placeholder="Find a company" />
          {value.length > 0 ? (
            <ul aria-label="In scope" className="flex flex-wrap gap-1">
              {value.map((c) => (
                <li key={c.company_id}>
                  <button
                    type="button"
                    aria-label={`Remove ${c.name}`}
                    onClick={() => toggle(c)}
                    className={cn(CHOICE, CHOICE_ON, "max-w-64")}
                  >
                    <span className="truncate">{c.name}</span>
                    <X aria-hidden="true" className="size-3 shrink-0" />
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-fg-muted">All companies: every Report FDI holds.</p>
          )}
          <ul aria-labelledby={`${base}-companies`} className="-mx-1 flex max-h-44 flex-col overflow-y-auto">
            {companies.isPending ? (
              <li aria-busy="true" className="flex flex-col gap-2 px-1 py-2">
                <Skeleton width="70%" />
                <Skeleton width="55%" />
                <Skeleton width="62%" />
              </li>
            ) : null}
            {list.map((c) => {
              const item = { company_id: c.id, name: c.name };
              const checked = chosen.has(c.id);
              return (
                <li key={c.id}>
                  <label className="flex cursor-pointer items-center gap-2 rounded-sm px-1 py-1.5 text-sm text-fg hover:bg-surface-2 has-disabled:cursor-not-allowed has-disabled:text-fg-subtle">
                    <input
                      type="checkbox"
                      className="size-3.5 accent-accent"
                      checked={checked}
                      disabled={!checked && value.length >= MAX_SCOPE}
                      onChange={() => toggle(item)}
                    />
                    <span className="truncate">{c.name}</span>
                  </label>
                </li>
              );
            })}
            {companies.isSuccess && list.length === 0 ? (
              <li className="px-1 py-2 text-sm text-fg-muted">No company matches.</li>
            ) : null}
            {companies.isError ? (
              <li role="alert" className="px-1 py-2 text-sm text-negative">
                {(companies.error as Error).message}
              </li>
            ) : null}
          </ul>
        </div>

        {onContextChange ? (
          <>
            <div role="group" aria-labelledby={`${base}-years`} className="flex flex-col gap-2 border-t border-line p-3">
              <p id={`${base}-years`} className="text-xs font-medium text-fg-muted">
                Fiscal years
              </p>
              {yearOptions.length > 0 ? (
                <div className="flex flex-wrap gap-1">
                  {yearOptions.map((fy) => (
                    <button
                      key={fy}
                      type="button"
                      aria-pressed={years.has(fy)}
                      onClick={() => toggleYear(fy)}
                      className={cn(CHOICE, "tabular", years.has(fy) ? CHOICE_ON : CHOICE_OFF)}
                    >
                      {years.has(fy) ? <Check aria-hidden="true" className="size-3" /> : null}
                      {fy}
                    </button>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-fg-muted">No Reports are on file for this scope yet.</p>
              )}
              {years.size === 0 && yearOptions.length > 0 ? (
                <p className="text-xs text-fg-muted">None chosen: FDI picks the years the question needs.</p>
              ) : null}
            </div>
            <div role="radiogroup" aria-labelledby={`${base}-basis`} className="flex flex-col gap-2 border-t border-line p-3">
              <p id={`${base}-basis`} className="text-xs font-medium text-fg-muted">
                Basis
              </p>
              <div className="flex flex-wrap gap-1">
                {BASES.map((b) => {
                  const on = context.basis === b.value;
                  return (
                    <button
                      key={b.label}
                      type="button"
                      role="radio"
                      aria-checked={on}
                      onClick={() => onContextChange({ ...context, basis: b.value })}
                      className={cn(CHOICE, on ? CHOICE_ON : CHOICE_OFF)}
                    >
                      {b.label}
                    </button>
                  );
                })}
              </div>
            </div>
          </>
        ) : null}

        <div className="flex items-center justify-between gap-2 border-t border-line p-2">
          <Button
            size="sm"
            variant="ghost"
            disabled={!value.length}
            onClick={() => onChange([])}
          >
            All companies
          </Button>
          <Button size="sm" variant="primary" onClick={() => setOpen(false)}>
            Done
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
