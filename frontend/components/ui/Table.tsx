"use client";

/** The ledger's table: a sticky header, optional sorting, an empty state.
 *
 *  Sorting is client-side over the rows given. A sortable column header is a
 *  button inside the <th>, and the <th> carries `aria-sort`, so the order is
 *  announced. Numbers sort numerically, strings by locale (digit-aware), and
 *  a missing value always sorts last whichever the direction. */

import type { ReactNode } from "react";
import { useMemo, useState } from "react";

import { cx } from "./cx";

export type SortDirection = "ascending" | "descending";
type Sortable = string | number | Date | null | undefined;

export interface Column<T> {
  key: string;
  header: ReactNode;
  /** The cell; defaults to `String(row[key])`. */
  cell?: (row: T) => ReactNode;
  /** Present => the column is sortable by this value. */
  sortValue?: (row: T) => Sortable;
  align?: "left" | "right";
  /** Right-aligned, in the tabular-figures data face. */
  numeric?: boolean;
}

export interface SortState {
  key: string;
  direction: SortDirection;
}

function compare(a: Exclude<Sortable, null | undefined>, b: Exclude<Sortable, null | undefined>): number {
  const av = a instanceof Date ? a.getTime() : a;
  const bv = b instanceof Date ? b.getTime() : b;
  if (typeof av === "number" && typeof bv === "number") return av - bv;
  return String(av).localeCompare(String(bv), undefined, { numeric: true, sensitivity: "base" });
}

const missing = (v: Sortable): v is null | undefined => v === null || v === undefined || v === "";

export function sortRows<T>(rows: T[], columns: Column<T>[], sort: SortState | null): T[] {
  const column = sort ? columns.find((c) => c.key === sort.key) : undefined;
  if (!sort || !column?.sortValue) return rows;
  const value = column.sortValue;
  const sign = sort.direction === "ascending" ? 1 : -1;
  return [...rows].sort((x, y) => {
    const a = value(x);
    const b = value(y);
    if (missing(a) || missing(b)) return missing(a) === missing(b) ? 0 : missing(a) ? 1 : -1;
    return sign * compare(a, b);
  });
}

export function Table<T>({
  columns,
  rows,
  rowKey,
  caption,
  initialSort = null,
  empty,
  loading = false,
  maxHeight,
  className,
}: {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  /** Names the table for assistive tech (visually hidden). */
  caption: string;
  initialSort?: SortState | null;
  /** Shown in a full-width row when there are no rows (and not loading). */
  empty?: ReactNode;
  loading?: boolean;
  /** Give the table its own scroll box, so the sticky header sticks to it
   *  rather than to the page. */
  maxHeight?: string;
  className?: string;
}) {
  const [sort, setSort] = useState<SortState | null>(initialSort);
  const sorted = useMemo(() => sortRows(rows, columns, sort), [rows, columns, sort]);

  const toggle = (key: string) =>
    setSort((s) =>
      s?.key === key
        ? { key, direction: s.direction === "ascending" ? "descending" : "ascending" }
        : { key, direction: "ascending" },
    );

  return (
    <div className={cx("table-scroll sheet", className)} style={maxHeight ? { maxHeight } : undefined}>
      <table className="ledger-table" aria-busy={loading || undefined}>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map((c) => {
              const right = c.align === "right" || c.numeric;
              const ariaSort = c.sortValue ? (sort?.key === c.key ? sort.direction : "none") : undefined;
              return (
                <th key={c.key} scope="col" className={right ? "num" : undefined} aria-sort={ariaSort}>
                  {c.sortValue ? (
                    <button type="button" onClick={() => toggle(c.key)}>
                      {c.header}
                      <span aria-hidden="true">
                        {sort?.key === c.key ? (sort.direction === "ascending" ? "↑" : "↓") : "↕"}
                      </span>
                    </button>
                  ) : (
                    c.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sorted.map((row) => (
            <tr key={rowKey(row)}>
              {columns.map((c) => (
                <td
                  key={c.key}
                  className={cx((c.align === "right" || c.numeric) && "num", c.numeric && "data")}
                >
                  {c.cell ? c.cell(row) : String((row as Record<string, unknown>)[c.key] ?? "")}
                </td>
              ))}
            </tr>
          ))}
          {loading ? (
            <tr>
              <td colSpan={columns.length} style={{ color: "var(--ink-soft)" }}>
                Loading…
              </td>
            </tr>
          ) : null}
          {!loading && rows.length === 0 && empty ? (
            <tr>
              <td colSpan={columns.length} style={{ color: "var(--ink-soft)" }}>
                {empty}
              </td>
            </tr>
          ) : null}
        </tbody>
      </table>
    </div>
  );
}
