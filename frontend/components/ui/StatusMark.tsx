import type { ReactNode } from "react";

/** The four states an analyst must notice (design system v2, ADR-0017), plus
 *  a neutral one. Each is a token triple in app/globals.css
 *  (--state-<state>-fg/-bg/-line) and is ALWAYS drawn with a glyph and a
 *  word as well as its colour, so it survives greyscale, a colour-blind
 *  reader and a screen reader alike (WCAG 1.4.1). Never the tether: a state
 *  is a judgement about work, not a source.
 *
 *  Distinct from components/research/StatusMark, which draws a Claim's
 *  verification status in the ledger's own tick/flag/struck marks. */
export type UiState = "running" | "awaiting" | "failed" | "verified" | "neutral";

export const STATE_PRESENTATION: Record<UiState, { glyph: string; label: string }> = {
  running: { glyph: "◌", label: "Running" },
  awaiting: { glyph: "◆", label: "Awaiting approval" },
  failed: { glyph: "✕", label: "Failed" },
  verified: { glyph: "✓", label: "Verified" },
  neutral: { glyph: "·", label: "" },
};

export function StatusMark({
  state,
  label,
  title,
}: {
  state: UiState;
  /** Overrides the state's default word (e.g. "Queued" in the running style). */
  label?: ReactNode;
  title?: string;
}) {
  const p = STATE_PRESENTATION[state];
  return (
    <span className="ui-status" data-state={state} title={title}>
      <span aria-hidden="true">{p.glyph}</span>
      {label ?? p.label}
    </span>
  );
}

/** A neutral chip for a count or a category -- not a state. */
export function Badge({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span className="ui-status" data-state="neutral" title={title}>
      {children}
    </span>
  );
}
