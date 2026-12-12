/** Every resolved Fact, as a button so the viewer can jump to the page that
 *  proves it.
 *
 *  Presentational only: props in, markup out. Method weight tracks evidence
 *  tier, mirroring `facts/domain/fog/reason.py::_tier` EXACTLY: memory, a section-
 *  confirmed lexical hit, and an EXACT lexical hit (score >= 0.95) are the
 *  heaviest evidence; an LLM judgement is mid; a bare token overlap is the
 *  lightest.
 *
 *  The score is what makes that possible. `lexical_match` returns method
 *  "name" for BOTH an exact hit (1.0) and a token-overlap guess (<= 0.9), so
 *  ranking on the method string alone would file every exact match under the
 *  weakest evidence there is -- the same conflation the backend had to fix in
 *  `_tier` itself.
 *
 *  The tier is drawn as weight and named in the row's tooltip; a fact with
 *  no proof says so in words, never by colour alone. */

import type { FogFact } from "@/lib/fog";
import { cn } from "@/components/ui/cn";
import { formatInr } from "@/lib/format";

const NO_PROOF = "no proof recorded";

/** Mirrors `facts/domain/fog/reason.py::_EXACT_SCORE`. */
const EXACT_SCORE = 0.95;

/** 3 strong, 2 a model's judgement, 1 a bare token overlap. Exported for
 *  its test. */
export function evidenceTier(method: string, score: number): 1 | 2 | 3 {
  if (method === "memory") return 3;
  if (method.startsWith("lexical:section")) return 3;
  if (method.startsWith("lexical") && score >= EXACT_SCORE) return 3;
  if (method === "llm") return 2;
  return 1;
}

const TIER = {
  3: { className: "font-semibold text-fg", name: "Strong evidence" },
  2: { className: "font-medium text-fg-muted", name: "A model's judgement" },
  1: { className: "font-normal text-fg-muted", name: "A loose match" },
} as const;

export function FactsPanel({
  facts,
  selected,
  onSelect,
}: {
  facts: FogFact[];
  selected: string | null;
  onSelect: (f: FogFact) => void;
}) {
  if (facts.length === 0) {
    return <p className="p-4 text-sm text-fg-muted">No facts.</p>;
  }

  return (
    <ul>
      {facts.map((fact) => {
        const hasProof = fact.method !== "";
        const tier = TIER[evidenceTier(fact.method, fact.score)];
        const isSelected = selected === fact.tag;
        return (
          <li key={fact.tag} className="border-b border-line last:border-b-0">
            <button
              type="button"
              onClick={() => onSelect(fact)}
              aria-pressed={isSelected}
              className={cn(
                "transition-ui focus-ring flex w-full items-baseline justify-between gap-4 px-4 py-2.5 text-left",
                isSelected ? "bg-accent-subtle" : "hover:bg-surface-2",
              )}
            >
              <span className="flex min-w-0 flex-col gap-0.5">
                <span className="font-mono text-sm font-medium text-fg">{fact.tag}</span>
                {hasProof ? (
                  <span
                    data-tier={evidenceTier(fact.method, fact.score)}
                    title={tier.name}
                    className={cn("text-xs", tier.className)}
                  >
                    {fact.method}
                  </span>
                ) : (
                  <span className="text-xs text-warning underline decoration-dotted underline-offset-2">{NO_PROOF}</span>
                )}
              </span>
              <span className="tabular shrink-0 text-sm text-fg">{formatInr(fact.value)}</span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
