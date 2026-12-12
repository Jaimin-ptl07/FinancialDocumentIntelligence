"use client";

/** An answer as FDI stands behind it (S9, #38; restyled for ADR-0028): the
 *  text with a citation chip on each cited figure, the verified Claims it
 *  rests on with their sources and checks, and -- in their own labelled
 *  section, never inline as fact -- the Claims FDI could not verify.
 *
 *  The pieces are exported one by one so the research thread can put a
 *  comparison table and the answer's actions between them. */

import { Check, ChevronDown, ChevronRight, CircleHelp, Minus, X } from "lucide-react";
import { useId, useMemo, useState } from "react";

import type { Citation, Claim, NotVerified } from "@/lib/api/schema";
import { checkLabel, claimFigure } from "@/lib/claims";
import type { EvidenceTarget } from "@/components/evidence/EvidencePanel";
import { Button, cn } from "@/components/ui";
import { Markdown } from "./chat/Markdown";
import { CitationChip } from "./CitationMark";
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

export type Numbered = ReturnType<typeof numberClaims>;

export const citationTarget = (c: Citation, label?: string, value?: string | null): EvidenceTarget => ({
  evidence_id: c.evidence_id,
  doc_id: c.doc_id,
  page: c.page,
  regions: c.bounding_regions,
  label: label ?? ([c.row_label, c.column_header].filter(Boolean).join(", ") || c.section || null),
  value: value ?? null,
  row_label: c.row_label,
  column_header: c.column_header,
  table_index: c.table_index,
});

/** The Evidence a numbered Claim opens: its first citation, or -- when the
 *  answer carries none for it -- the Claim's own first Evidence id. */
export function claimTarget(entry: Numbered[number] | undefined): EvidenceTarget | null {
  if (!entry) return null;
  const first = entry.citations[0];
  if (first) return citationTarget(first, entry.claim.text, entry.claim.value);
  const id = entry.claim.evidence_ids?.[0];
  return id ? { evidence_id: id, label: entry.claim.text, value: entry.claim.value } : null;
}

/** The answer's text with its citation chips. */
export function AnswerText({
  text,
  numbered,
  activeEvidence,
  onOpenEvidence,
}: {
  text: string;
  numbered: Numbered;
  activeEvidence?: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
}) {
  const known = useMemo(() => new Set(numbered.map((x) => x.n)), [numbered]);
  const byNumber = useMemo(() => new Map(numbered.map((x) => [x.n, x.claim])), [numbered]);
  return (
    <Markdown
      text={text}
      known={known}
      claims={byNumber}
      renderMark={(n, key, figure) => {
        const entry = numbered.find((x) => x.n === n);
        return (
          <CitationChip
            key={key}
            n={n}
            figure={figure}
            active={Boolean(activeEvidence && entry?.citations.some((c) => c.evidence_id === activeEvidence))}
            onOpen={() => {
              const target = claimTarget(entry);
              if (target) onOpenEvidence(target);
            }}
          />
        );
      }}
    />
  );
}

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
  const others = claims.filter((c) => c.status !== "verified");
  return (
    <div className="flex flex-col gap-4">
      <AnswerText text={text} numbered={numbered} activeEvidence={activeEvidence} onOpenEvidence={onOpenEvidence} />
      {numbered.length > 0 ? (
        <VerifiedClaims numbered={numbered} activeEvidence={activeEvidence} onOpenEvidence={onOpenEvidence} />
      ) : null}
      {notVerified.length > 0 || others.length > 0 ? <NotVerifiedBlock notVerified={notVerified} claims={others} /> : null}
    </div>
  );
}

/** The verified Claims behind an answer, open by default: the product's
 *  promise is that every figure shows where it came from. */
export function VerifiedClaims({
  numbered,
  activeEvidence,
  onOpenEvidence,
}: {
  numbered: Numbered;
  activeEvidence?: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
}) {
  const [open, setOpen] = useState(true);
  const bodyId = useId();
  return (
    <section aria-label="Verified claims" className="rounded-md border border-line bg-surface-1">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setOpen((v) => !v)}
        className="focus-ring transition-ui flex w-full cursor-pointer items-center gap-2 rounded-md px-3 py-2 text-left text-sm font-medium text-fg hover:bg-surface-2"
      >
        {open ? (
          <ChevronDown aria-hidden="true" className="size-4 text-fg-muted" />
        ) : (
          <ChevronRight aria-hidden="true" className="size-4 text-fg-muted" />
        )}
        Verified claims
        <span className="tabular text-fg-muted">{numbered.length}</span>
      </button>
      <ol id={bodyId} hidden={!open} className="border-t border-line">
        {numbered.map((entry) => (
          <VerifiedRow key={entry.claim.claim_id} entry={entry} activeEvidence={activeEvidence} onOpenEvidence={onOpenEvidence} />
        ))}
      </ol>
    </section>
  );
}

function VerifiedRow({
  entry,
  activeEvidence,
  onOpenEvidence,
}: {
  entry: Numbered[number];
  activeEvidence?: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
}) {
  const { n, claim, citations } = entry;
  const [checks, setChecks] = useState(false);
  const figure = claimFigure(claim);
  return (
    <li className="border-b border-line px-3 py-2 last:border-b-0">
      <div className="flex items-start gap-3">
        <span className="tabular mt-0.5 inline-flex h-4 min-w-4 shrink-0 items-center justify-center rounded-sm bg-surface-2 px-1 text-xs font-medium text-fg-muted">
          {n}
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-sm text-fg">{claim.text}</p>
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-muted">
            <StatusMark status={claim.status} />
            {figure ? <span className="tabular">{figure.replaceAll(" · ", ", ")}</span> : null}
            {citations.map((c, i) => (
              <button
                key={`${c.evidence_id}-${i}`}
                type="button"
                aria-label={`Open source ${n} on page ${c.page ?? "unknown"}`}
                aria-pressed={activeEvidence === c.evidence_id}
                onClick={() => onOpenEvidence(citationTarget(c, claim.text, claim.value))}
                className={cn(
                  "focus-ring transition-ui tabular cursor-pointer rounded-sm px-1 font-medium text-accent hover:bg-accent-subtle",
                  activeEvidence === c.evidence_id && "bg-accent-subtle",
                )}
              >
                {c.page != null ? `Page ${c.page}` : "Source"}
              </button>
            ))}
          </div>
        </div>
        <Button size="sm" variant="ghost" aria-expanded={checks} onClick={() => setChecks((v) => !v)}>
          Checks
        </Button>
      </div>
      {checks ? <CheckList claim={claim} /> : null}
    </li>
  );
}

export function CheckList({ claim }: { claim: Claim }) {
  if (!claim.checks?.length) {
    return <p className="mt-2 pl-7 text-xs text-fg-muted">No checks were recorded.</p>;
  }
  return (
    <ul aria-label="Checks" className="mt-2 flex flex-col gap-1 pl-7">
      {claim.checks.map((c) => (
        <li key={c.check} className="flex items-start gap-2 text-xs">
          {c.passed === true ? (
            <Check aria-hidden="true" className="mt-0.5 size-3 shrink-0 text-verified" />
          ) : c.passed === false ? (
            <X aria-hidden="true" className="mt-0.5 size-3 shrink-0 text-negative" />
          ) : (
            <Minus aria-hidden="true" className="mt-0.5 size-3 shrink-0 text-fg-subtle" />
          )}
          <span className="font-medium text-fg">{checkLabel(c.check)}</span>
          <span className="sr-only">{c.passed === true ? "passed" : c.passed === false ? "failed" : "did not apply"}</span>
          {c.detail ? <span className="text-fg-muted">{c.detail}</span> : null}
        </li>
      ))}
    </ul>
  );
}

/** Claims FDI does not stand behind -- shown so the reader knows what was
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
    <section aria-label="Could not verify" className="rounded-md border border-unverified-line bg-unverified-subtle px-3 py-2">
      <h4 className="flex items-center gap-2 text-sm font-medium text-fg">
        <CircleHelp aria-hidden="true" className="size-4 text-unverified" />
        Could not verify
        <span className="tabular text-fg-muted">{rows.length}</span>
      </h4>
      <p className="mt-0.5 text-xs text-fg-muted">FDI does not stand behind these. They are not part of the answer.</p>
      <ul className="mt-2 flex flex-col gap-2">
        {rows.map((r) => (
          <li key={r.id} className="flex items-start gap-3 text-sm">
            <div className="min-w-0 flex-1">
              <p className="text-fg">{r.text}</p>
              {r.reason ? <p className="text-xs text-fg-muted">{r.reason}</p> : null}
            </div>
            <StatusMark status={r.status} />
          </li>
        ))}
      </ul>
    </section>
  );
}
