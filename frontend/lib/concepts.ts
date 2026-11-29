/** Concepts an Invitee reads a Company by (S9, #38). The tags are FDI's
 *  Concept tags (S5); the catalogue of Metrics (`/api/v1/analytics/metrics`)
 *  names every Concept its formulas use, and `conceptsFromMetrics` turns it
 *  into the list the financial-history picker offers. */

import type { Fact, MetricDefinition } from "./api/schema";

export interface ConceptOption {
  tag: string;
  label: string;
}

/** The headline figures on a Company's overview. Revenue is asked under
 *  both its tags: a Report presents it gross (RFOGRS) or net (RFONET). */
export const KEY_CONCEPTS: ConceptOption[] = [
  { tag: "RFOGRS", label: "Revenue from operations" },
  { tag: "RFONET", label: "Revenue from operations (net)" },
  { tag: "PBTR", label: "Profit before tax" },
  { tag: "PATR", label: "Profit after tax" },
  { tag: "TOTEQNR", label: "Total equity" },
  { tag: "TOTBOR", label: "Total borrowings" },
];

const humanise = (name: string) => name.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

/** Every Concept the Metric catalogue uses, labelled by the input's name. */
export function conceptsFromMetrics(metrics: readonly MetricDefinition[]): ConceptOption[] {
  const out = new Map<string, string>(KEY_CONCEPTS.map((c) => [c.tag, c.label]));
  for (const m of metrics) {
    for (const input of m.inputs ?? []) {
      const i = input as { name?: unknown; concepts?: unknown };
      const tags = Array.isArray(i.concepts) ? i.concepts.filter((t): t is string => typeof t === "string") : [];
      const name = typeof i.name === "string" ? i.name.replace(/_prior$/, "") : null;
      tags.forEach((tag) => {
        if (!out.has(tag)) out.set(tag, name ? humanise(name) : tag);
      });
    }
  }
  return [...out].map(([tag, label]) => ({ tag, label }));
}

/** A Financial fact's figure as printed, with its unit ("₹ crore"). */
export function factFigure(fact: Pick<Fact, "value" | "printed" | "unit">): string {
  const shown = fact.value ?? fact.printed;
  if (shown === null || shown === undefined || shown === "") return "—";
  const n = Number(shown);
  const figure = Number.isFinite(n)
    ? new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 }).format(n)
    : String(shown);
  return fact.unit?.label ? `${figure} ${fact.unit.label}` : figure;
}
