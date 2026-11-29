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

export type AnswerSegment = { text: string } | { mark: number };

/** Split an answer into text and `[n]` reference marks -- `[1]`, `[2, 3]`
 *  and `[2][3]` all mark the verified Claims they number. A bracketed number
 *  that names no cited Claim stays text: the mark only exists where the
 *  Evidence does. */
export function segmentAnswer(text: string, known: ReadonlySet<number>): AnswerSegment[] {
  const out: AnswerSegment[] = [];
  const pattern = /\[(\d+(?:\s*,\s*\d+)*)\]/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    const numbers = match[1].split(",").map((n) => Number(n.trim()));
    if (!numbers.every((n) => known.has(n))) continue;
    if (match.index! > last) out.push({ text: text.slice(last, match.index) });
    numbers.forEach((n) => out.push({ mark: n }));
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
