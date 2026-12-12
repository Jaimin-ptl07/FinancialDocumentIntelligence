/** How a Claim's verification status is drawn (S9, #38).
 *
 *  The ledger's own conventions, never a hue: verified is the tick (weight +
 *  glyph, `--tick`); not verified / inconclusive is the flag (underline,
 *  `--flag`); contradicted is struck ink. `--tether` is never used here --
 *  a status is a judgement, not provenance. */

import type { ClaimStatus } from "./api/schema";

export interface StatusPresentation {
  label: string;
  glyph: string;
  /** The ledger mark the status is carried by. */
  mark: "tick" | "flag" | "struck";
  /** One line an Invitee can read without the legend. */
  meaning: string;
}

const PRESENTATION: Record<ClaimStatus, StatusPresentation> = {
  verified: {
    label: "Verified",
    glyph: "✓",
    mark: "tick",
    meaning: "FDI checked this against its Evidence and stands behind it.",
  },
  unsupported: {
    label: "Not verified",
    glyph: "?",
    mark: "flag",
    meaning: "The cited Evidence does not support it.",
  },
  contradicted: {
    label: "Contradicted",
    glyph: "✕",
    mark: "struck",
    meaning: "The Evidence says otherwise.",
  },
  inconclusive: {
    label: "Inconclusive",
    glyph: "~",
    mark: "flag",
    meaning: "There was not enough Evidence to decide.",
  },
  pending: {
    label: "Inconclusive",
    glyph: "~",
    mark: "flag",
    meaning: "It was never checked, so FDI does not stand behind it.",
  },
};

export const presentStatus = (status: string): StatusPresentation =>
  PRESENTATION[status as ClaimStatus] ?? PRESENTATION.inconclusive;

/** The checks a Claim went through, readable. */
const CHECKS: Record<string, string> = {
  evidence_exists: "Evidence exists",
  company: "Company",
  fiscal_year: "Fiscal year",
  basis: "Basis",
  unit: "Unit",
  value: "Value",
  reconciliation: "Reconciles with FDI's recomputation",
  qualitative_support: "Supported by the cited text",
};

export const checkLabel = (check: string) =>
  CHECKS[check] ?? check.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

export type AnswerSegment = { text: string } | { mark: number; figure?: string };

/** What a figure Claim carries that lets its printed figure be found. */
export interface FigureClaim {
  kind?: string | null;
  value?: string | null;
}

const FIGURE_TAIL =
  /(?:(?:₹|Rs\.?|INR)\s?)?\(?[-−]?\d[\d,]*(?:\.\d+)?\)?(?:\s?%|\s?(?:lakh crore|crore|cr|lakhs?|million|billion|bn|mn|bps|times)\b\.?)?$/i;

const amountOf = (text: string): number | null => {
  const digits = text.match(/\d[\d,]*(?:\.\d+)?/);
  if (!digits) return null;
  const n = Number(digits[0].replace(/,/g, ""));
  return Number.isFinite(n) ? n : null;
};

/** The figure a reference mark follows, when the text right before the mark
 *  prints the Claim's own value ("... was ₹2,67,021 crore [1]"): where it
 *  starts in `before`, so the figure and its mark can be drawn as one chip.
 *  Null when the text there is not that value -- a mark is never glued to a
 *  number the Claim does not carry. */
export function figureBefore(before: string, claim: FigureClaim | undefined): { start: number; figure: string } | null {
  if (!claim || claim.kind !== "figure" || !claim.value) return null;
  const trimmed = before.replace(/\s+$/, "");
  const match = trimmed.match(FIGURE_TAIL);
  if (!match || match.index === undefined) return null;
  const printed = amountOf(match[0]);
  const carried = amountOf(claim.value);
  if (printed === null || carried === null || printed !== carried) return null;
  // Inside emphasis the span cannot be lifted out without breaking it.
  if (/[*_`]$/.test(trimmed.slice(0, match.index))) return null;
  return { start: match.index, figure: match[0] };
}

/** Split an answer into text and `[n]` reference marks -- `[1]`, `[2, 3]`
 *  and `[2][3]` all mark the verified Claims they number. A bracketed number
 *  that names no cited Claim stays text: the mark only exists where the
 *  Evidence does. Given the Claims by number, a mark that directly follows
 *  its Claim's printed figure takes that figure with it. */
export function segmentAnswer(
  text: string,
  known: ReadonlySet<number>,
  claims?: ReadonlyMap<number, FigureClaim>,
): AnswerSegment[] {
  const out: AnswerSegment[] = [];
  const pattern = /\[(\d+(?:\s*,\s*\d+)*)\]/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    const numbers = match[1].split(",").map((n) => Number(n.trim()));
    if (!numbers.every((n) => known.has(n))) continue;
    let before = text.slice(last, match.index);
    const found = claims && before ? figureBefore(before, claims.get(numbers[0])) : null;
    if (found) before = before.slice(0, found.start);
    if (before) out.push({ text: before });
    numbers.forEach((n, i) => out.push(found && i === 0 ? { mark: n, figure: found.figure } : { mark: n }));
    last = match.index! + match[0].length;
  }
  if (last < text.length) out.push({ text: text.slice(last) });
  return out;
}

/** A figure Claim's value as the ledger prints it: the value with its unit,
 *  then its Fiscal year and basis -- "2,67,021 crore · FY2025-26 ·
 *  consolidated". Null for a qualitative Claim. */
export function claimFigure(claim: {
  kind?: string | null;
  value?: string | null;
  unit?: string | null;
  fiscal_year?: string | null;
  basis?: string | null;
}): string | null {
  if (claim.kind !== "figure" || !claim.value) return null;
  const amount = [claim.value, claim.unit].filter(Boolean).join(" ");
  return [amount, claim.fiscal_year, claim.basis].filter(Boolean).join(" · ");
}
