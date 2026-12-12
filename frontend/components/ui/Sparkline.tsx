import { cn } from "./cn";

export interface SparkPoint {
  /** What the point is, for the text alternative: a Fiscal year. */
  label: string;
  /** `null` is a gap: the line breaks there rather than inventing a value. */
  value: number | null;
}

/** The SVG path(s) for a series, one per unbroken run of values. Exported
 *  for its test. */
export function sparkPaths(values: readonly (number | null)[], width: number, height: number, pad = 2): string[] {
  const known = values.filter((v): v is number => v !== null && Number.isFinite(v));
  if (known.length === 0) return [];
  const min = Math.min(...known);
  const max = Math.max(...known);
  const span = max - min || 1;
  const step = values.length > 1 ? (width - 2 * pad) / (values.length - 1) : 0;
  const x = (i: number) => (values.length > 1 ? pad + i * step : width / 2);
  // A flat series sits on the middle line, not the floor.
  const y = (v: number) => (max === min ? height / 2 : height - pad - ((v - min) / span) * (height - 2 * pad));

  const paths: string[] = [];
  let run: string[] = [];
  values.forEach((v, i) => {
    if (v === null || !Number.isFinite(v)) {
      if (run.length) paths.push(run.join(" "));
      run = [];
      return;
    }
    run.push(`${run.length ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`);
  });
  if (run.length) paths.push(run.join(" "));
  return paths;
}

/** A trend in a glance: one line across the available Fiscal years, the
 *  latest point marked. It is a picture of numbers printed beside it, so its
 *  text alternative is a sentence, not the data. */
export function Sparkline({
  points,
  width = 96,
  height = 28,
  tone = "neutral",
  label,
  className,
}: {
  points: readonly SparkPoint[];
  width?: number;
  height?: number;
  tone?: "neutral" | "positive" | "negative" | "accent";
  /** What the line shows, e.g. "Revenue". */
  label: string;
  className?: string;
}) {
  const values = points.map((p) => p.value);
  const paths = sparkPaths(values, width, height);
  const known = points.filter((p) => p.value !== null);
  if (known.length < 2) {
    return <span className={cn("text-xs text-fg-subtle", className)}>Not enough years for a trend</span>;
  }
  const first = known[0];
  const last = known[known.length - 1];
  const direction = last.value! > first.value! ? "up" : last.value! < first.value! ? "down" : "flat";
  const lastIndex = points.lastIndexOf(last);
  const min = Math.min(...known.map((p) => p.value!));
  const max = Math.max(...known.map((p) => p.value!));
  const cx = points.length > 1 ? 2 + (lastIndex * (width - 4)) / (points.length - 1) : width / 2;
  const cy = max === min ? height / 2 : height - 2 - ((last.value! - min) / (max - min)) * (height - 4);

  return (
    <svg
      role="img"
      aria-label={`${label}: ${direction} from ${first.label} to ${last.label}, ${known.length} years`}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      className={cn(
        "shrink-0 overflow-visible",
        tone === "positive" && "text-positive",
        tone === "negative" && "text-negative",
        tone === "accent" && "text-accent",
        tone === "neutral" && "text-fg-muted",
        className,
      )}
    >
      {paths.map((d, i) => (
        <path key={i} d={d} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      ))}
      <circle cx={cx} cy={cy} r="2.5" fill="currentColor" />
    </svg>
  );
}
