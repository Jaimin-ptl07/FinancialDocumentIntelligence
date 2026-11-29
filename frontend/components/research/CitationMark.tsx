"use client";

/** The `[n]` reference mark on a cited figure in an answer or a report.
 *  Provenance, so it is one of the few elements allowed the tether: it says
 *  "this figure came from there", and clicking it opens the Evidence on its
 *  PDF page. Superscript, like the note reference in a printed report. */
export function CitationMark({
  n,
  label,
  active,
  disabled,
  onOpen,
}: {
  n: number;
  label: string;
  active?: boolean;
  disabled?: boolean;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onOpen}
      disabled={disabled}
      aria-label={label}
      aria-pressed={active}
      className="data"
      style={{
        verticalAlign: "super",
        fontSize: "var(--text-2xs)",
        lineHeight: 1,
        fontWeight: active ? 600 : 500,
        color: active ? "var(--leaf)" : "var(--tether)",
        background: active ? "var(--tether)" : "transparent",
        border: active ? "1px solid var(--tether)" : "1px solid var(--rule)",
        borderRadius: "var(--radius-sm)",
        padding: "1px 3px",
        margin: "0 1px",
        textDecoration: active ? "none" : "underline",
        textUnderlineOffset: "2px",
        cursor: disabled ? "default" : "pointer",
      }}
    >
      {n}
    </button>
  );
}
