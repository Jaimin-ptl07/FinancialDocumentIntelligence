import { ArrowDownRight, ArrowRight, ArrowUpRight } from "lucide-react";
import { type ReactNode, useId } from "react";

import { cn } from "./cn";
import { Skeleton } from "./Skeleton";
import { Sparkline, type SparkPoint } from "./Sparkline";

export interface StatChange {
  /** The change as printed: "+8.4%", "−120 bps". */
  text: string;
  direction: "up" | "down" | "flat";
  /** Whether up is good. Revenue up is good; borrowings up is not a
   *  judgement, so leave it "neutral". */
  sentiment?: "positive" | "negative" | "neutral";
  /** What it is compared with: "vs FY2024-25". */
  against?: string;
}

const ARROW = { up: ArrowUpRight, down: ArrowDownRight, flat: ArrowRight };

/** One headline figure: what it is, the value with its unit, how it moved,
 *  and its trend. `children` (or `evidence`) is where a figure's link to its
 *  source goes -- a number here is never a dead end. */
export function StatCard({
  label,
  value,
  unit,
  period,
  change,
  trend,
  evidence,
  loading = false,
  empty,
  className,
}: {
  label: ReactNode;
  /** The formatted figure, without its unit. */
  value?: ReactNode;
  /** Always shown: "₹ Cr", "%". */
  unit?: ReactNode;
  /** The Fiscal year the value is for. */
  period?: ReactNode;
  change?: StatChange | null;
  trend?: { points: readonly SparkPoint[]; label: string };
  /** A citation chip or "View source" control. */
  evidence?: ReactNode;
  loading?: boolean;
  /** Shown instead of a value when there is none, e.g. "Not reported". */
  empty?: ReactNode;
  className?: string;
}) {
  const headingId = useId();
  const sentiment = change?.sentiment ?? "neutral";
  const Arrow = change ? ARROW[change.direction] : null;
  return (
    <section
      aria-labelledby={headingId}
      aria-busy={loading || undefined}
      className={cn("flex min-w-0 flex-col gap-3 rounded-lg border border-line bg-surface-1 p-4", className)}
    >
      <header className="flex items-baseline justify-between gap-2">
        <h3 id={headingId} className="truncate text-sm font-medium text-fg-muted">{label}</h3>
        {period ? <span className="tabular shrink-0 text-xs text-fg-subtle">{period}</span> : null}
      </header>

      {loading ? (
        <div className="flex flex-col gap-2">
          <Skeleton width="60%" height="2rem" />
          <Skeleton width="40%" height="1rem" />
        </div>
      ) : value === undefined || value === null ? (
        <p className="text-sm text-fg-subtle">{empty ?? "Not available"}</p>
      ) : (
        <>
          <div className="flex items-end justify-between gap-3">
            <p className="flex min-w-0 items-baseline gap-1.5">
              <span className="tabular truncate text-2xl font-semibold tracking-tight text-fg">{value}</span>
              {unit ? <span className="shrink-0 text-sm text-fg-muted">{unit}</span> : null}
            </p>
            {trend ? (
              <Sparkline
                points={trend.points}
                label={trend.label}
                tone={sentiment === "neutral" ? "neutral" : sentiment}
              />
            ) : null}
          </div>
          <footer className="flex flex-wrap items-center justify-between gap-2">
            {change && Arrow ? (
              <p className="flex items-center gap-1 text-xs">
                <span
                  className={cn(
                    "tabular inline-flex items-center gap-0.5 font-medium",
                    sentiment === "positive" && "text-positive",
                    sentiment === "negative" && "text-negative",
                    sentiment === "neutral" && "text-fg-muted",
                  )}
                >
                  <Arrow aria-hidden="true" className="size-3.5" />
                  <span className="sr-only">{change.direction === "up" ? "Up" : change.direction === "down" ? "Down" : "Unchanged"} </span>
                  {change.text}
                </span>
                {change.against ? <span className="text-fg-subtle">{change.against}</span> : null}
              </p>
            ) : (
              <span />
            )}
            {evidence}
          </footer>
        </>
      )}
    </section>
  );
}
