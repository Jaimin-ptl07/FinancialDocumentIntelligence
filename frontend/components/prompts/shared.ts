/** What the registry screen's eval and history panels share: readers for
 *  the untyped JSON an eval run stores, the shared class lists, and the one
 *  refresh every registry write ends with. */

import { useQueryClient } from "@tanstack/react-query";

import {
  registryEstimateKey,
  registryModelKey,
  registryOperationsKey,
  registryPromptKey,
  useSessionGeneration,
} from "@/lib/llmRegistry";

/** Secondary text: a class list. */
export const soft = "text-sm text-fg-muted";
/** A short bulleted list (drops, regressed items, gate problems). */
export const list = "m-0 list-disc pl-5 text-sm text-fg";
/** A block of prompt text or code: monospace is right here, it is code. */
export const codeBox =
  "m-0 max-h-96 overflow-auto rounded-md border border-line bg-surface-2 p-3 font-mono text-xs leading-relaxed text-fg focus-ring";
/** A small heading inside a panel. */
export const subhead = "m-0 text-xs font-medium text-fg-muted";
/** A card that holds one editor or one gate. */
export const card = "flex min-w-0 flex-col gap-4 rounded-lg border border-line bg-surface-1 p-4";
/** A mutation's refusal, inline. */
export const refusal = "m-0 text-sm text-negative";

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
