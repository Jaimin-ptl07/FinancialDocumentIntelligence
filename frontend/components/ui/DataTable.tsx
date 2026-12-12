"use client";

/** The table every list in the app is built on.
 *
 *  - **Sorting**: client-side over the rows given. A sortable header is a
 *    button inside its `<th>`, and the `<th>` carries `aria-sort`.
 *  - **Columns**: the reader can show and hide them ("Columns" menu), and
 *    the choice is remembered per `tableId`. A column that is empty on every
 *    row (`isEmpty`) starts hidden, so a table never spends width on dashes.
 *  - **Keyboard**: one row is in the Tab order. `j`/`k` or the arrows move
 *    between rows, Home/End jump, Enter opens the row (`onRowOpen`).
 *  - **States**: skeleton rows while loading, an inline error with retry,
 *    and an empty state with one action.
 *  - **Row actions** appear on hover and on focus, at the row's end. */

import { ArrowDown, ArrowUp, ChevronsUpDown, Columns3 } from "lucide-react";
import { Fragment, type KeyboardEvent, type ReactNode, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { Button } from "./Button";
import { cn } from "./cn";
import { ErrorState } from "./Feedback";
import { Menu, MenuCheckboxItem, MenuContent, MenuLabel, MenuTrigger } from "./Menu";
import { Skeleton } from "./Skeleton";
import { type SortState, sortRows } from "./Table";

type Sortable = string | number | Date | null | undefined;

export interface DataColumn<T> {
  key: string;
  /** The header text. Also names the column in the Columns menu. */
  header: string;
  cell: (row: T) => ReactNode;
  /** Present => sortable by this value. */
  sortValue?: (row: T) => Sortable;
  /** Right-aligned, tabular figures. */
  numeric?: boolean;
  /** True when this row has nothing to show in the column. A column empty
   *  on every row is hidden until the reader asks for it. */
  isEmpty?: (row: T) => boolean;
  /** Hidden until the reader asks for it. */
  defaultHidden?: boolean;
  /** Always shown; left out of the Columns menu (the row's name). */
  pinned?: boolean;
  /** A Tailwind width class for the column, e.g. "w-40". */
  width?: string;
}

// ------------------------------------------------------- column visibility

const listeners = new Set<() => void>();
const memory = new Map<string, string>();
const storageKey = (tableId: string) => `fdi-table-columns:${tableId}`;

function readSaved(tableId: string): string {
  try {
    return localStorage.getItem(storageKey(tableId)) ?? memory.get(tableId) ?? "";
  } catch {
    return memory.get(tableId) ?? "";
  }
}

function writeSaved(tableId: string, value: string) {
  memory.set(tableId, value);
  try {
    localStorage.setItem(storageKey(tableId), value);
  } catch {
    // Private browsing: the choice holds for this tab only.
  }
  listeners.forEach((l) => l());
}

const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => void listeners.delete(l);
};

/** The reader's explicit choices: `{ key: true }` shown, `{ key: false }`
 *  hidden. A column with no entry follows its default. */
function useColumnChoices(tableId: string | undefined): [Record<string, boolean>, (key: string, shown: boolean) => void] {
  const [local, setLocal] = useState<Record<string, boolean>>({});
  const saved = useSyncExternalStore(
    subscribe,
    () => (tableId ? readSaved(tableId) : ""),
    () => "",
  );
  const choices = useMemo<Record<string, boolean>>(() => {
    if (!tableId) return local;
    try {
      return saved ? (JSON.parse(saved) as Record<string, boolean>) : {};
    } catch {
      return {};
    }
  }, [tableId, saved, local]);
  const set = (key: string, shown: boolean) => {
    const next = { ...choices, [key]: shown };
    if (tableId) writeSaved(tableId, JSON.stringify(next));
    else setLocal(next);
  };
  return [choices, set];
}

/** Which columns to draw. Exported for its test. */
export function visibleColumns<T>(
  columns: readonly DataColumn<T>[],
  rows: readonly T[],
  choices: Readonly<Record<string, boolean>>,
  loaded: boolean,
): DataColumn<T>[] {
  return columns.filter((c) => {
    if (c.pinned) return true;
    if (c.key in choices) return choices[c.key];
    if (c.defaultHidden) return false;
    // Only once the rows are in: an empty table is not a table of empties.
    if (c.isEmpty && loaded && rows.length > 0) return !rows.every(c.isEmpty);
    return true;
  });
}

// ------------------------------------------------------------------ table

export interface DataTableProps<T> {
  columns: readonly DataColumn<T>[];
  rows: readonly T[];
  rowKey: (row: T) => string;
  /** Names the table for assistive tech (visually hidden). */
  caption: string;
  /** Remembers the reader's columns across visits. */
  tableId?: string;
  initialSort?: SortState | null;
  loading?: boolean;
  error?: unknown;
  onRetry?: () => void;
  /** Shown instead of rows when there are none: an `<EmptyState>`. */
  empty?: ReactNode;
  /** Enter on a row, or a click on it. */
  onRowOpen?: (row: T) => void;
  /** A click on a row (and Space on a focused one), when that is not the
   *  same as opening it: a list whose click previews and whose Enter opens. */
  onRowClick?: (row: T) => void;
  /** The row whose preview is open: drawn selected. */
  selectedKey?: string | null;
  /** Buttons at the row's end, shown on hover and focus. */
  rowActions?: (row: T) => ReactNode;
  /** Names a row for its action group, e.g. the Company's name. */
  rowLabel?: (row: T) => string;
  /** More about a row, drawn full-width directly under it (a failure's
   *  explanation). Return null for a row with nothing open. */
  renderExpanded?: (row: T) => ReactNode;
  /** Left of the Columns button: a search, filter chips. */
  toolbar?: ReactNode;
  /** Gives the table its own scroll box, so the header sticks to it. */
  maxHeight?: string;
  className?: string;
}

const SKELETON_ROWS = 6;

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  caption,
  tableId,
  initialSort = null,
  loading = false,
  error,
  onRetry,
  empty,
  onRowOpen,
  onRowClick,
  selectedKey = null,
  rowActions,
  rowLabel,
  renderExpanded,
  toolbar,
  maxHeight,
  className,
}: DataTableProps<T>) {
  const [sort, setSort] = useState<SortState | null>(initialSort);
  const [choices, setChoice] = useColumnChoices(tableId);
  const [active, setActive] = useState<string | null>(null);
  const body = useRef<HTMLTableSectionElement>(null);

  const shown = useMemo(() => visibleColumns(columns, rows, choices, !loading), [columns, rows, choices, loading]);
  const sorted = useMemo(
    () =>
      sortRows(
        [...rows],
        shown.map((c) => ({ key: c.key, header: c.header, sortValue: c.sortValue })),
        sort,
      ),
    [rows, shown, sort],
  );
  const optional = columns.filter((c) => !c.pinned);
  const onRowPress = onRowClick ?? onRowOpen;
  const failed = error !== undefined && error !== null && error !== false;
  // The row in the Tab order: the last one focused, else the selected one,
  // else the first.
  const keys = sorted.map(rowKey);
  const tabStop = active && keys.includes(active) ? active : selectedKey && keys.includes(selectedKey) ? selectedKey : keys[0];

  const toggleSort = (key: string) =>
    setSort((s) =>
      s?.key === key
        ? { key, direction: s.direction === "ascending" ? "descending" : "ascending" }
        : { key, direction: "ascending" },
    );

  const focusRow = (index: number) => {
    const row = body.current?.querySelectorAll<HTMLTableRowElement>("tr[data-row]")[index];
    row?.focus();
  };

  const onRowKeyDown = (event: KeyboardEvent<HTMLTableRowElement>, index: number, row: T) => {
    // Keys typed into a control inside the row belong to that control.
    if (event.target !== event.currentTarget) return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const last = sorted.length - 1;
    const move = (to: number) => {
      event.preventDefault();
      focusRow(Math.max(0, Math.min(last, to)));
    };
    switch (event.key) {
      case "j":
      case "ArrowDown":
        return move(index + 1);
      case "k":
      case "ArrowUp":
        return move(index - 1);
      case "Home":
        return move(0);
      case "End":
        return move(last);
      case "Enter":
        if (onRowOpen) {
          event.preventDefault();
          onRowOpen(row);
        }
        return;
      case " ":
        if (onRowClick) {
          event.preventDefault();
          onRowClick(row);
        }
    }
  };

  return (
    <div className={cn("flex min-w-0 flex-col gap-3", className)}>
      {toolbar || optional.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">{toolbar}</div>
          {optional.length > 0 ? (
            <Menu>
              <MenuTrigger asChild>
                <Button size="sm" variant="ghost">
                  <Columns3 aria-hidden="true" className="size-3.5" />
                  Columns
                </Button>
              </MenuTrigger>
              <MenuContent align="end">
                <MenuLabel>Show columns</MenuLabel>
                {optional.map((c) => (
                  <MenuCheckboxItem
                    key={c.key}
                    checked={shown.some((s) => s.key === c.key)}
                    onCheckedChange={(checked) => setChoice(c.key, checked === true)}
                    // Keep the menu open: choosing columns is rarely one click.
                    onSelect={(e) => e.preventDefault()}
                  >
                    {c.header}
                  </MenuCheckboxItem>
                ))}
              </MenuContent>
            </Menu>
          ) : null}
        </div>
      ) : null}

      {failed ? <ErrorState title={`${caption} did not load`} error={error} onRetry={onRetry} /> : null}

      {!failed && !loading && rows.length === 0 && empty ? (
        empty
      ) : !failed ? (
        <div
          className="overflow-auto rounded-lg border border-line bg-surface-1"
          style={maxHeight ? { maxHeight } : undefined}
        >
          <table className="w-full border-separate border-spacing-0 text-sm" aria-busy={loading || undefined}>
            <caption className="sr-only">{caption}</caption>
            <thead>
              <tr>
                {shown.map((c) => {
                  const ariaSort = c.sortValue ? (sort?.key === c.key ? sort.direction : "none") : undefined;
                  const Icon = sort?.key === c.key ? (sort.direction === "ascending" ? ArrowUp : ArrowDown) : ChevronsUpDown;
                  return (
                    <th
                      key={c.key}
                      scope="col"
                      aria-sort={ariaSort}
                      className={cn(
                        "sticky top-0 z-10 h-9 whitespace-nowrap border-b border-line bg-surface-1 px-3 text-xs font-medium text-fg-muted",
                        c.numeric ? "text-right" : "text-left",
                        c.width,
                      )}
                    >
                      {c.sortValue ? (
                        <button
                          type="button"
                          onClick={() => toggleSort(c.key)}
                          className={cn(
                            "transition-ui focus-ring -mx-1 inline-flex items-center gap-1 rounded-sm px-1 hover:text-fg",
                            sort?.key === c.key && "text-fg",
                          )}
                        >
                          {c.header}
                          <Icon aria-hidden="true" className={cn("size-3", sort?.key !== c.key && "text-fg-subtle")} />
                        </button>
                      ) : (
                        c.header
                      )}
                    </th>
                  );
                })}
                {rowActions ? (
                  <th scope="col" className="sticky top-0 z-10 h-9 border-b border-line bg-surface-1 px-3">
                    <span className="sr-only">Actions</span>
                  </th>
                ) : null}
              </tr>
            </thead>
            <tbody ref={body}>
              {loading
                ? Array.from({ length: SKELETON_ROWS }, (_, r) => (
                    <tr key={r} aria-hidden="true">
                      {shown.map((c, i) => (
                        <td key={c.key} className="h-11 border-b border-line px-3 last:border-b-0">
                          <Skeleton width={i === 0 ? "70%" : "50%"} />
                        </td>
                      ))}
                      {rowActions ? <td className="border-b border-line" /> : null}
                    </tr>
                  ))
                : sorted.map((row, index) => {
                    const key = rowKey(row);
                    const selected = key === selectedKey;
                    const expanded = renderExpanded?.(row) ?? null;
                    return (
                      <Fragment key={key}>
                      <tr
                        data-row=""
                        tabIndex={key === tabStop ? 0 : -1}
                        aria-selected={selectedKey !== null ? selected : undefined}
                        onFocus={(e) => {
                          if (e.target === e.currentTarget) setActive(key);
                        }}
                        onKeyDown={(e) => onRowKeyDown(e, index, row)}
                        onClick={
                          onRowPress
                            ? (e) => {
                                // A click on a link or button in the row is that control's.
                                if ((e.target as HTMLElement).closest("a, button, input, select, [role='menuitem']")) return;
                                onRowPress(row);
                              }
                            : undefined
                        }
                        className={cn(
                          "group/row transition-ui outline-none",
                          "hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:row-focus",
                          onRowPress && "cursor-pointer",
                          selected && "bg-accent-subtle hover:bg-accent-subtle",
                        )}
                      >
                        {shown.map((c) => (
                          <td
                            key={c.key}
                            className={cn(
                              "h-11 border-b border-line px-3 align-middle group-last/row:border-b-0",
                              c.numeric && "tabular text-right",
                            )}
                          >
                            {c.cell(row)}
                          </td>
                        ))}
                        {rowActions ? (
                          <td className="h-11 w-px whitespace-nowrap border-b border-line px-2 align-middle group-last/row:border-b-0">
                            <div
                              role="group"
                              aria-label={rowLabel ? `Actions for ${rowLabel(row)}` : "Row actions"}
                              className="flex items-center justify-end gap-1 opacity-0 transition-ui focus-within:opacity-100 group-hover/row:opacity-100 group-focus/row:opacity-100 has-[[data-state=open]]:opacity-100"
                            >
                              {rowActions(row)}
                            </div>
                          </td>
                        ) : null}
                      </tr>
                      {expanded !== null ? (
                        <tr data-expanded="">
                          <td colSpan={shown.length + (rowActions ? 1 : 0)} className="border-b border-line bg-surface-2 px-3 py-3">
                            {expanded}
                          </td>
                        </tr>
                      ) : null}
                      </Fragment>
                    );
                  })}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}
