/** What the registry screen's eval and history panels share: readers for
 *  the untyped JSON an eval run stores, the soft text style, and the one
 *  refresh every registry write ends with. */

import { useQueryClient } from "@tanstack/react-query";

import {
  registryEstimateKey,
  registryModelKey,
  registryOperationsKey,
  registryPromptKey,
  useSessionGeneration,
} from "@/lib/llmRegistry";

export const soft = { fontSize: "var(--text-sm)", color: "var(--ink-soft)" } as const;
/** A short bulleted list (drops, regressed items, gate problems). */
export const list = { margin: 0, paddingLeft: "var(--sp-5)", fontSize: "var(--text-sm)" } as const;

// An eval run's `verdict` and `scores`, and a version's promotion evidence,
// are JSON the backend writes (pipeline/llm_eval `_finish`, the export
// bundle's `eval`); every reader treats a missing key as absent.
export type Json = Record<string, unknown>;
export const asRecord = (v: unknown): Json | null =>
  (v && typeof v === "object" && !Array.isArray(v) ? (v as Json) : null);
export const asStrings = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : []);

/** Read everything a registry write can move again: the gate (operations),
 *  every prompt and model detail (live, draft, history) and the estimates
 *  (what is left of today's cap). */
export function useRegistryRefresh() {
  const client = useQueryClient();
  const generation = useSessionGeneration();
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: registryOperationsKey(generation) }),
      client.invalidateQueries({ queryKey: registryPromptKey(generation) }),
      client.invalidateQueries({ queryKey: registryModelKey(generation) }),
      client.invalidateQueries({ queryKey: registryEstimateKey(generation) }),
    ]);
}
