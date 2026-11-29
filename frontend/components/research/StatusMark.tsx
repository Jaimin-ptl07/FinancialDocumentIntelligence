import { presentStatus } from "@/lib/claims";

/** A Claim's status in the ledger's own marks: verified is weight + tick
 *  glyph, not verified / inconclusive is the flag's underline, contradicted
 *  is struck ink. Never the tether: a status is a judgement, not a source. */
export function StatusMark({ status }: { status: string }) {
  const s = presentStatus(status);
  return (
    <span
      className="data"
      title={s.meaning}
      style={{
        display: "inline-flex",
        alignItems: "baseline",
        gap: "var(--sp-1)",
        fontSize: "var(--text-2xs)",
        letterSpacing: "0.04em",
        textTransform: "uppercase",
        whiteSpace: "nowrap",
        fontWeight: s.mark === "tick" ? 600 : 500,
        color: s.mark === "tick" ? "var(--tick)" : s.mark === "flag" ? "var(--flag)" : "var(--ink-soft)",
        textDecoration:
          s.mark === "flag" ? "underline" : s.mark === "struck" ? "line-through" : undefined,
        textDecorationStyle: s.mark === "flag" ? "dotted" : undefined,
        textUnderlineOffset: "3px",
      }}
    >
      <span aria-hidden="true">{s.glyph}</span>
      {s.label}
    </span>
  );
}
