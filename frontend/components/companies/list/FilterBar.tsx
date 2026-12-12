"use client";

/** The Companies list's toolbar: the search field and a chip per filter
 *  (sector, latest fiscal year, extraction status, workspace). A chip names
 *  its filter while it is off and its value while it is on, and opens a menu
 *  of the values the list actually holds. */

import { ChevronDown, Plus } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/Button";
import { cn } from "@/components/ui/cn";
import {
  Menu,
  MenuContent,
  MenuItem,
  MenuLabel,
  MenuRadioGroup,
  MenuRadioItem,
  MenuSeparator,
  MenuTrigger,
} from "@/components/ui/Menu";
import { Search } from "@/components/ui/Search";
import type { ExtractionState } from "@/components/ui/StatusPill";
import type { WorkspaceSummary } from "@/lib/api/schema";
import { EXTRACTION_LABELS } from "./data";

export interface ChipOption {
  value: string;
  label: string;
}

const ANY = "";

/** One filter. `value` null is "not filtering". */
export function FilterChip({
  label,
  anyLabel,
  value,
  options,
  onChange,
  children,
}: {
  /** "Sector" */
  label: string;
  /** "Any sector" */
  anyLabel: string;
  value: string | null;
  options: readonly ChipOption[];
  onChange: (value: string | null) => void;
  /** More menu items, under the values. */
  children?: ReactNode;
}) {
  const chosen = options.find((o) => o.value === value);
  const active = value !== null;
  return (
    <Menu>
      <MenuTrigger asChild>
        <button
          type="button"
          data-active={active || undefined}
          className={cn(
            "transition-ui focus-ring inline-flex h-8 max-w-64 items-center gap-1.5 rounded-md border px-2.5 text-sm",
            active
              ? "border-transparent bg-accent-subtle font-medium text-accent"
              : "border-line-strong bg-surface-1 text-fg-muted hover:bg-surface-2 hover:text-fg",
          )}
        >
          <span className="truncate">{active ? `${label}: ${chosen?.label ?? value}` : label}</span>
          <ChevronDown aria-hidden="true" className="size-3.5 shrink-0" />
        </button>
      </MenuTrigger>
      <MenuContent className="max-h-80 w-60 overflow-y-auto">
        <MenuLabel>{label}</MenuLabel>
        <MenuRadioGroup value={value ?? ANY} onValueChange={(v) => onChange(v === ANY ? null : v)}>
          <MenuRadioItem value={ANY}>{anyLabel}</MenuRadioItem>
          {options.map((o) => (
            <MenuRadioItem key={o.value} value={o.value}>
              {o.label}
            </MenuRadioItem>
          ))}
        </MenuRadioGroup>
        {children}
      </MenuContent>
    </Menu>
  );
}

const STATUS_OPTIONS: ChipOption[] = (Object.keys(EXTRACTION_LABELS) as ExtractionState[]).map((value) => ({
  value,
  label: EXTRACTION_LABELS[value],
}));

export function FilterBar({
  text,
  onText,
  sector,
  sectors,
  onSector,
  fy,
  fiscalYears,
  onFy,
  status,
  onStatus,
  workspaceId,
  workspaces,
  onWorkspace,
  onNewWorkspace,
  filtering,
  onClear,
}: {
  text: string;
  onText: (value: string) => void;
  sector: string | null;
  sectors: readonly ChipOption[];
  onSector: (value: string | null) => void;
  fy: string | null;
  fiscalYears: readonly ChipOption[];
  onFy: (value: string | null) => void;
  status: ExtractionState | null;
  onStatus: (value: ExtractionState | null) => void;
  workspaceId: string | null;
  workspaces: readonly WorkspaceSummary[];
  onWorkspace: (id: string | null) => void;
  onNewWorkspace: () => void;
  /** Whether anything "Clear filters" would clear is set. */
  filtering: boolean;
  onClear: () => void;
}) {
  return (
    <div role="group" aria-label="Filters" className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
      <Search
        className="w-80 max-w-full"
        label="Find a Company"
        placeholder="Name, alias, NSE or BSE code, ISIN, CIN"
        value={text}
        onChange={onText}
        shortcut={["/"]}
        data-page-search=""
      />
      <FilterChip label="Sector" anyLabel="Any sector" value={sector} options={sectors} onChange={onSector} />
      <FilterChip label="Latest FY" anyLabel="Any fiscal year" value={fy} options={fiscalYears} onChange={onFy} />
      <FilterChip
        label="Extraction"
        anyLabel="Any status"
        value={status}
        options={STATUS_OPTIONS}
        onChange={(v) => onStatus(v as ExtractionState | null)}
      />
      <FilterChip
        label="Workspace"
        anyLabel="All companies"
        value={workspaceId}
        options={workspaces.map((w) => ({ value: w.id, label: w.name }))}
        onChange={onWorkspace}
      >
        <MenuSeparator />
        <MenuItem icon={<Plus className="size-3.5" />} onSelect={onNewWorkspace}>
          New workspace
        </MenuItem>
      </FilterChip>
      {filtering ? (
        <Button variant="ghost" size="sm" onClick={onClear}>
          Clear filters
        </Button>
      ) : null}
    </div>
  );
}
