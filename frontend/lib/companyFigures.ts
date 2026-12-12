/** How a Company's figures are read off its financial history for the
 *  Overview cards and the Financials table (ADR-0028). Pure, so the screens
 *  and their tests agree on one set of rules:
 *
 *  - a figure is rescaled (crore / lakh / million) only when the backend
 *    gave its value in rupees AND it was printed in thousands or more; a
 *    per-share amount or a ratio is shown exactly as printed, with its unit;
 *  - a year-on-year change is only ever taken against the Fiscal year
 *    immediately before, never across a gap. */

import type { Fact, History, MetricResult } from "./api/schema";
import { factFigure } from "./concepts";
import { formatChange, moneyParts, type MoneyScale, type NegativeStyle } from "./format";

export interface NumberStyle {
  scale: MoneyScale;
  negatives: NegativeStyle;
}

/** The fact's amount in rupees when it can be rescaled; else null. */
export function factRupees(fact: Pick<Fact, "normalised" | "unit"> | null | undefined): number | null {
  if (!fact || fact.normalised === null || fact.normalised === undefined) return null;
  if (!fact.unit?.currency) return null;
  const printedScale = Number(fact.unit.scale);
  if (!Number.isFinite(printedScale) || printedScale < 1000) return null;
  const rupees = Number(fact.normalised);
  return Number.isFinite(rupees) ? rupees : null;
}

export interface ShownFigure {
  /** The digits as the reader asked for them, or the figure as printed. */
  figure: string;
  /** "₹ Cr" for a rescaled figure; null when the unit is inside `figure`. */
  unit: string | null;
  negative: boolean;
}

/** A fact as it is drawn: rescaled when it can be, as printed otherwise. */
export function shownFigure(fact: Pick<Fact, "value" | "printed" | "unit" | "normalised">, style: NumberStyle): ShownFigure {
  const parts = moneyParts(factRupees(fact), style);
  if (parts) return { figure: parts.figure, unit: parts.unit, negative: parts.negative };
  return { figure: factFigure(fact), unit: null, negative: false };
}

/** The year a Fiscal year starts in ("FY2025-26" -> 2025); NaN if unreadable. */
export const fiscalYearStart = (fiscalYear: string) => Number(fiscalYear.match(/(\d{4})/)?.[1] ?? NaN);

export interface SeriesPoint {
  fiscalYear: string;
  fact: Fact | null;
  rupees: number | null;
}

export interface FigureSeries {
  concept: string;
  /** Oldest Fiscal year first. */
  points: SeriesPoint[];
}

/** One Concept's facts across the history's Fiscal years, oldest first. */
export function seriesOf(history: History, concept: string): FigureSeries | null {
  const row = history.rows.find((r) => r.concept === concept);
  if (!row) return null;
  const points = row.cells
    .map((c) => ({ fiscalYear: c.fiscal_year, fact: c.fact ?? null, rupees: factRupees(c.fact) }))
    .sort((a, b) => fiscalYearStart(a.fiscalYear) - fiscalYearStart(b.fiscalYear));
  return { concept, points };
}

/** The first of `concepts` that has a fact in the newest year any of them
 *  reports (revenue is printed gross by some Reports and net by others);
 *  null when none has a fact at all. */
export function firstReported(history: History, concepts: readonly string[]): FigureSeries | null {
  const all = concepts.map((c) => seriesOf(history, c)).filter((s): s is FigureSeries => s !== null);
  const newest = (s: FigureSeries) => Math.max(-Infinity, ...s.points.filter((p) => p.fact).map((p) => fiscalYearStart(p.fiscalYear)));
  const best = Math.max(-Infinity, ...all.map(newest));
  if (best === -Infinity) return null;
  return all.find((s) => newest(s) === best) ?? null;
}

/** The newest point that has a fact. */
export const latestPoint = (series: FigureSeries): SeriesPoint | null =>
  [...series.points].reverse().find((p) => p.fact !== null) ?? null;

/** The point for the Fiscal year immediately before `point`, if it has one. */
export function priorPoint(series: FigureSeries, point: SeriesPoint): SeriesPoint | null {
  const start = fiscalYearStart(point.fiscalYear);
  return series.points.find((p) => p.fact !== null && fiscalYearStart(p.fiscalYear) === start - 1) ?? null;
}

export interface Movement {
  text: string;
  direction: "up" | "down" | "flat";
}

const directionOf = (delta: number): Movement["direction"] => (delta > 0 ? "up" : delta < 0 ? "down" : "flat");

/** Year-on-year change of an amount, as a percentage. */
export function moneyMovement(current: number | null, prior: number | null): Movement | null {
  const text = formatChange(current, prior);
  if (text === null || current === null || prior === null) return null;
  return { text, direction: text === "0.0%" ? "flat" : directionOf(current - prior) };
}

/** Year-on-year change of a percentage, in percentage points: "+1.2 pp". */
export function pointsMovement(current: number | null, prior: number | null): Movement | null {
  if (current === null || prior === null || !Number.isFinite(current) || !Number.isFinite(prior)) return null;
  const delta = current - prior;
  const digits = Math.abs(delta).toFixed(1);
  if (digits === "0.0") return { text: "0.0 pp", direction: "flat" };
  return { text: `${delta > 0 ? "+" : "−"}${digits} pp`, direction: directionOf(delta) };
}

export interface MetricPoint {
  fiscalYear: string;
  /** Null when the backend would not calculate it for that year. */
  value: number | null;
  result: MetricResult;
}

/** A Metric's results across Fiscal years, oldest first; only an `ok`
 *  result carries a value. */
export function metricSeries(results: readonly MetricResult[]): MetricPoint[] {
  return results
    .map((result) => {
      const n = result.status === "ok" && result.value !== null ? Number(result.value) : NaN;
      return { fiscalYear: result.fiscal_year, value: Number.isFinite(n) ? n : null, result };
    })
    .sort((a, b) => fiscalYearStart(a.fiscalYear) - fiscalYearStart(b.fiscalYear));
}
