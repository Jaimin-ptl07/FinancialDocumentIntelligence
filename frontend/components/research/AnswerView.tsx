"use client";

/** An answer as FDI stands behind it (S9, #38): the text with a reference
 *  mark on each cited figure, the Claims it rests on with their status and
 *  checks, and -- in their own labelled block, never inline as fact -- the
 *  Claims FDI could not verify. */

import { useMemo, useState } from "react";

import type { Citation, Claim, NotVerified } from "@/lib/api/schema";
import { checkLabel, segmentAnswer } from "@/lib/claims";
import type { EvidenceTarget } from "@/components/evidence/EvidencePanel";
import { CitationMark } from "./CitationMark";
import { StatusMark } from "./StatusMark";

/** Each verified Claim's number `n` (1-based, in order) as the answer's
 *  `[n]` marks use it, with the citations that support it. */
export function numberClaims(claims: readonly Claim[], citations: readonly Citation[]) {
  const verified = claims.filter((c) => c.status === "verified");
  return verified.map((claim, i) => ({
    n: i + 1,
    claim,
    citations: citations.filter((c) => (c.claims ?? []).includes(i + 1)),
  }));
}

export const citationTarget = (c: Citation, label?: string): EvidenceTarget => ({
  evidence_id: c.evidence_id,
  doc_id: c.doc_id,
  page: c.page,
  regions: c.bounding_regions,
  label:
    label ??
    ([c.row_label, c.column_header].filter(Boolean).join(" · ") || c.section || null),
});

export function AnswerView({
  text,
  claims,
  citations,
  notVerified,
  activeEvidence,
  onOpenEvidence,
}: {
  text: string;
  claims: readonly Claim[];
  citations: readonly Citation[];
  notVerified: readonly NotVerified[];
  activeEvidence?: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
}) {
  const numbered = useMemo(() => numberClaims(claims, citations), [claims, citations]);
  const known = useMemo(() => new Set(numbered.map((x) => x.n)), [numbered]);
  const segments = useMemo(() => segmentAnswer(text, known), [text, known]);
  const others = claims.filter((c) => c.status !== "verified");

  const open = (n: number) => {
    const entry = numbered.find((x) => x.n === n);
    const first = entry?.citations[0];
    if (first) onOpenEvidence(citationTarget(first, entry?.claim.text));
    else if (entry?.claim.evidence_ids[0]) {
      onOpenEvidence({ evidence_id: entry.claim.evidence_ids[0], label: entry.claim.text });
    }
  };

  return (
    <div>
      <p style={{ whiteSpace: "pre-wrap", fontSize: "var(--text-base)", lineHeight: 1.6 }}>
        {segments.map((s, i) =>
          "text" in s ? (
            <span key={i}>{s.text}</span>
          ) : (
            <CitationMark
              key={i}
              n={s.mark}
              label={`Show the Evidence for claim ${s.mark}`}
              active={Boolean(
                activeEvidence &&
                  numbered.find((x) => x.n === s.mark)?.citations.some(
                    (c) => c.evidence_id === activeEvidence,
                  ),
              )}
              onOpen={() => open(s.mark)}
            />
          ),
        )}
      </p>

      {numbered.length > 0 ? (
        <ClaimTable
          title="What FDI verified"
          rows={numbered.map((x) => ({ n: x.n, claim: x.claim, citations: x.citations }))}
          activeEvidence={activeEvidence}
          onOpenEvidence={onOpenEvidence}
        />
      ) : null}

      {notVerified.length > 0 || others.length > 0 ? (
        <NotVerifiedBlock notVerified={notVerified} claims={others} />
      ) : null}
    </div>
  );
}

function ClaimTable({
  title,
  rows,
  activeEvidence,
  onOpenEvidence,
}: {
  title: string;
  rows: { n: number; claim: Claim; citations: Citation[] }[];
  activeEvidence?: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
}) {
  const [expanded, setExpanded] = useState<string | null>(null);
  return (
    <section aria-label={title} style={{ marginTop: "var(--sp-4)" }}>
      <h3 className="eyebrow" style={{ marginBottom: "var(--sp-2)" }}>
        {title}
      </h3>
      <ol style={{ borderTop: "1px solid var(--rule-soft)" }}>
        {rows.map(({ n, claim, citations }) => (
          <li
            key={claim.claim_id}
            style={{ borderBottom: "1px solid var(--rule-soft)", padding: "var(--sp-2) 0" }}
          >
            <div className="flex items-baseline" style={{ gap: "var(--sp-2)" }}>
              <span className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-faint)", width: "2ch" }}>
                {n}
              </span>
              <span style={{ flex: 1, fontSize: "var(--text-sm)" }}>{claim.text}</span>
              <StatusMark status={claim.status} />
              {citations.map((c, i) => (
                <CitationMark
                  key={c.evidence_id}
                  n={n}
                  label={`Show Evidence ${i + 1} of claim ${n} on page ${c.page ?? "unknown"}`}
                  active={activeEvidence === c.evidence_id}
                  onOpen={() => onOpenEvidence(citationTarget(c, claim.text))}
                />
              ))}
              <button
                type="button"
                className="btn"
                style={{ padding: "0 var(--sp-2)", fontSize: "var(--text-2xs)" }}
                aria-expanded={expanded === claim.claim_id}
                onClick={() => setExpanded(expanded === claim.claim_id ? null : claim.claim_id)}
              >
                Checks
              </button>
            </div>
            {expanded === claim.claim_id ? <CheckList claim={claim} /> : null}
          </li>
        ))}
      </ol>
    </section>
  );
}

export function CheckList({ claim }: { claim: Claim }) {
  if (!claim.checks?.length) {
    return (
      <p style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", margin: "var(--sp-2) 0 0 3ch" }}>
        No checks were recorded.
      </p>
    );
  }
  return (
    <ul aria-label="Checks" style={{ margin: "var(--sp-2) 0 0 3ch" }}>
      {claim.checks.map((c) => (
        <li key={c.check} className="flex items-baseline" style={{ gap: "var(--sp-2)", fontSize: "var(--text-xs)" }}>
          <span aria-hidden="true" className="data" style={{ width: "1.5ch", fontWeight: c.passed ? 600 : 400 }}>
            {c.passed === true ? "✓" : c.passed === false ? "✕" : "–"}
          </span>
          <span style={{ fontWeight: 500 }}>{checkLabel(c.check)}</span>
          <span className="sr-only">
            {c.passed === true ? "passed" : c.passed === false ? "failed" : "did not apply"}
          </span>
          {c.detail ? <span style={{ color: "var(--ink-soft)" }}>{c.detail}</span> : null}
        </li>
      ))}
    </ul>
  );
}

/** Claims FDI does not stand behind -- shown so the Invitee knows what was
 *  attempted, but labelled and set apart, never read as an answer. */
export function NotVerifiedBlock({
  notVerified,
  claims,
}: {
  notVerified: readonly NotVerified[];
  claims: readonly Claim[];
}) {
  const rows =
    notVerified.length > 0
      ? notVerified.map((x) => ({ id: x.claim_id, text: x.text, status: x.status, reason: x.reason }))
      : claims.map((c) => ({ id: c.claim_id, text: c.text, status: c.status, reason: c.reason ?? "" }));
  return (
    <section
      aria-label="Not verified"
      style={{
        marginTop: "var(--sp-4)",
        padding: "var(--sp-3)",
        border: "1px dashed var(--rule)",
        borderRadius: "var(--radius)",
        background: "var(--flag-wash)",
      }}
    >
      <h3 className="eyebrow">Not verified — FDI does not stand behind these</h3>
      <ul style={{ marginTop: "var(--sp-2)" }}>
        {rows.map((r) => (
          <li key={r.id} style={{ padding: "var(--sp-1) 0", fontSize: "var(--text-sm)" }}>
            <div className="flex items-baseline" style={{ gap: "var(--sp-2)" }}>
              <span style={{ flex: 1, color: "var(--ink-soft)" }}>{r.text}</span>
              <StatusMark status={r.status} />
            </div>
            {r.reason ? (
              <div style={{ fontSize: "var(--text-xs)", color: "var(--ink-faint)" }}>{r.reason}</div>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}
