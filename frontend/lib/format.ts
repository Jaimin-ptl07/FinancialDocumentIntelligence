const INDIAN_GROUPING = new Intl.NumberFormat("en-IN", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

/** field_name is a display label the extraction schema deliberately reuses
 *  across modules (e.g. "Cash on hand" appears under both Balance Sheet and
 *  a note) -- it cannot key a React list or identify a selected row without
 *  colliding. Pairing it with its position in the fields array a given
 *  extraction response returns gives every row a unique, stable id. */
export function fieldId(index: number, fieldName: string): string {
  return `${index}:${fieldName}`;
}

/** A dual-period field (schema `periods` set) comes back from the extractor
 *  as `{current, prior}` rather than a scalar — see extractor.py's
 *  build_unit_messages prompt contract. Guarded structurally, not by field
 *  name, since dual-period-ness is a schema property or the caller's. */
export function isDualPeriod(value: unknown): value is { current: unknown; prior: unknown } {
  return (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value) &&
    "current" in value &&
    "prior" in value
  );
}

/** Extracted values arrive as `unknown` — the schema's data_type says what the
 *  field SHOULD be, but the model may return anything, and a failed extraction
 *  returns null. Numbers are grouped lakh/crore style because every source
 *  document in this corpus is an Indian statutory filing. */
export function formatAmount(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number" && Number.isFinite(value)) {
    return INDIAN_GROUPING.format(value);
  }
  if (isDualPeriod(value)) {
    return formatAmount(value.current);
  }
  if (typeof value === "object") {
    return JSON.stringify(value);
  }
  return String(value);
}

/** Confidence rendered as ink density: a value the model is unsure about
 *  literally looks faded on the page, the way a weak carbon copy does. Floored
 *  at 0.45 so it stays legible — a fully transparent figure would be a bug,
 *  not a signal. */
export function inkOpacity(confidence: number): number {
  const clamped = clamp(confidence);
  return Number((0.45 + 0.55 * clamped).toFixed(4));
}

export function formatConfidence(confidence: number): string {
  return clamp(confidence).toFixed(2);
}

/** Byte sizes are shown to help an analyst recognize a filing, not to audit
 *  storage, so one decimal place and MB is as precise as it needs to be. */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const INR_CURRENCY = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 2,
});

/** Cost figures (costing feature) are always shown in Rupees, grouped
 *  lakh/crore style like formatAmount -- Intl's "en-IN" locale does this
 *  natively for currency too. */
export function formatInr(amount: number): string {
  return INR_CURRENCY.format(amount);
}

/** Percentages appear beside counts across the analytics screen; keeping them
 *  whole-numbered stops a row of tiles turning into decimal noise. */
export function formatPercent(fraction: number): string {
  return `${Math.round(clamp(fraction) * 100)}%`;
}

function clamp(value: number): number {
  return Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0));
}

/** How long something ran: "42 s", "3 min 5 s"; "—" before it started.
 *  A run still going is measured up to now. */
export function duration(start: string | null | undefined, end: string | null | undefined): string {
  if (!start) return "—";
  const ms = (end ? Date.parse(end) : Date.now()) - Date.parse(start);
  if (!Number.isFinite(ms) || ms < 0) return "—";
  const s = Math.round(ms / 1000);
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`;
}

const DAY = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric" });

/** "29 Nov 2026" for an ISO timestamp; "—" for none or an unreadable one. */
export function formatDay(iso: string | null | undefined): string {
  if (!iso) return "—";
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? "—" : DAY.format(at);
}

// ---------------------------------------------------------------------------
// Money, as the redesign prints it (ADR-0028): ₹, a scale the reader chose,
// and the unit ALWAYS labelled. These take an amount in rupees; turning a
// Financial fact's printed value into rupees is the caller's job.
// ---------------------------------------------------------------------------

export type MoneyScale = "crore" | "lakh" | "million";
/** Accountants' parentheses, or a true minus sign (U+2212). */
export type NegativeStyle = "parentheses" | "minus";

export const MONEY_SCALES: Record<MoneyScale, { divisor: number; unit: string; name: string; locale: string }> = {
  crore: { divisor: 1e7, unit: "Cr", name: "Crore", locale: "en-IN" },
  lakh: { divisor: 1e5, unit: "L", name: "Lakh", locale: "en-IN" },
  // Western grouping: a reader who thinks in millions reads 1,234,567.
  million: { divisor: 1e6, unit: "Mn", name: "Million", locale: "en-US" },
};

export interface MoneyOptions {
  scale?: MoneyScale;
  negatives?: NegativeStyle;
  /** Decimal places; by default none at 100 units or more, else up to two. */
  decimals?: number;
}

export interface MoneyParts {
  /** "2,55,324" -- the digits, sign applied per `negatives`, no symbol. */
  figure: string;
  /** "₹ Cr" -- always shown beside the figure. */
  unit: string;
  /** "₹2,55,324 Cr" or "(₹1,204 Cr)". */
  text: string;
  negative: boolean;
}

/** An amount in rupees, split for a layout that sets the unit apart (a stat
 *  card, a column header). `null` for a missing or unreadable amount. */
export function moneyParts(rupees: number | null | undefined, options: MoneyOptions = {}): MoneyParts | null {
  if (rupees === null || rupees === undefined || !Number.isFinite(rupees)) return null;
  const { scale = "crore", negatives = "parentheses" } = options;
  const s = MONEY_SCALES[scale];
  const scaled = Math.abs(rupees) / s.divisor;
  const decimals = options.decimals ?? (scaled >= 100 ? 0 : 2);
  const digits = new Intl.NumberFormat(s.locale, {
    minimumFractionDigits: options.decimals ?? 0,
    maximumFractionDigits: decimals,
  }).format(scaled);
  // -0.001 crore rounds to "0": not a negative worth printing.
  const negative = rupees < 0 && /[1-9]/.test(digits);
  const figure = !negative ? digits : negatives === "parentheses" ? `(${digits})` : `−${digits}`;
  const body = `₹${digits} ${s.unit}`;
  const text = !negative ? body : negatives === "parentheses" ? `(${body})` : `−${body}`;
  return { figure, unit: `₹ ${s.unit}`, text, negative };
}

/** "₹2,55,324 Cr"; "—" for a missing amount. */
export function formatMoney(rupees: number | null | undefined, options: MoneyOptions = {}): string {
  return moneyParts(rupees, options)?.text ?? "—";
}

/** A signed percentage change between two amounts: "+8.4%", "−3.1%", "0.0%".
 *  `null` when there is no base to compare with. */
export function formatChange(current: number | null | undefined, prior: number | null | undefined): string | null {
  if (current === null || current === undefined || prior === null || prior === undefined) return null;
  if (!Number.isFinite(current) || !Number.isFinite(prior) || prior === 0) return null;
  const pct = ((current - prior) / Math.abs(prior)) * 100;
  const digits = Math.abs(pct).toFixed(1);
  if (digits === "0.0") return "0.0%";
  return `${pct > 0 ? "+" : "−"}${digits}%`;
}

/** One spelling for a Fiscal year everywhere: "FY2025-26". Reports and the
 *  API spell it several ways ("2025-26", "FY 2025-2026", "FY26", "FY2026" --
 *  the last two name the year it ENDS in). Anything unrecognised is returned
 *  unchanged rather than guessed at. */
export function formatFiscalYear(value: string | null | undefined): string {
  if (!value) return "—";
  const v = value.trim();
  const range = v.match(/^(?:FY)?\s*(\d{4})\s*[-–/]\s*(\d{2}|\d{4})$/i);
  if (range) return `FY${range[1]}-${range[2].slice(-2)}`;
  const ending = v.match(/^FY\s*(\d{2}|\d{4})$/i);
  if (ending) {
    const end = ending[1].length === 2 ? 2000 + Number(ending[1]) : Number(ending[1]);
    return `FY${end - 1}-${String(end).slice(-2)}`;
  }
  return v;
}

const RELATIVE = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
const RELATIVE_STEPS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** "3 hours ago", "yesterday", "2 months ago"; "just now" inside a minute;
 *  "—" for none. Pair it with `formatDateTime` in a tooltip. */
export function formatRelative(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return "—";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "—";
  const seconds = Math.round((at.getTime() - now.getTime()) / 1000);
  for (const [unit, size] of RELATIVE_STEPS) {
    if (Math.abs(seconds) >= size) return RELATIVE.format(Math.trunc(seconds / size), unit);
  }
  return "just now";
}

const DATE_TIME = new Intl.DateTimeFormat("en-IN", {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "numeric",
  minute: "2-digit",
});

/** "29 Nov 2026, 4:05 pm": the exact moment behind a relative time. */
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? "—" : DATE_TIME.format(at);
}
