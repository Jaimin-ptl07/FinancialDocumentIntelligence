/** The prompt & model registry screen's shared half (R6, spec 2026-12-02
 *  sec 5.6): who may see it, and how a draft's place at the gate reads.
 *
 *  There is no "me" endpoint that says whether the signed-in user is an
 *  admin; the registry's own `GET /context` answers admins and 403s
 *  everyone else. So that one request is the answer, for the navigation
 *  and the page alike: a 403 is "not an admin" (data, not an error), and
 *  it is asked once per sign-in -- `staleTime: Infinity` keeps navigation
 *  from re-asking. Every registry key carries lib/auth's session generation,
 *  bumped on each sign-in and sign-out, so the answer never outlives its
 *  user: not after a sign-out, and not after a session that merely expired
 *  (which clears nothing) followed by someone else signing in. The server
 *  gates every registry route anyway; hiding the section is presentation,
 *  not the access boundary. */

import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import type { RegistryContext, RegistryDraftSummary, RegistryOperation } from "@/lib/api/schema";
import { getRegistryContext } from "@/lib/api/v1client";
import { ApiError, onSessionChange, sessionGeneration } from "@/lib/auth";

/** Which sign-in the cache belongs to (see lib/auth `sessionGeneration`). */
export const useSessionGeneration = () =>
  useSyncExternalStore(onSessionChange, sessionGeneration, () => 0);

export const registryContextKey = (generation: number) =>
  ["llm-registry", "context", generation] as const;
export const registryOperationsKey = (generation: number) =>
  ["llm-registry", "operations", generation] as const;
/** One prompt's detail; `registryPromptKey(generation)` alone is the prefix
 *  of every prompt's, for invalidating them all. */
export const registryPromptKey = (generation: number, name?: string) =>
  (name === undefined ? ["llm-registry", "prompt", generation] : ["llm-registry", "prompt", generation, name]) as readonly unknown[];

/** One operation's model config; `registryModelKey(generation)` alone is
 *  the prefix of every operation's. */
export const registryModelKey = (generation: number, op?: string) =>
  (op === undefined ? ["llm-registry", "model", generation] : ["llm-registry", "model", generation, op]) as readonly unknown[];

/** One eval run (polled while it is queued or running). */
export const registryEvalKey = (generation: number, id: string) =>
  ["llm-registry", "eval", generation, id] as const;
/** A draft's eval estimate; `registryEstimateKey(generation)` alone is the
 *  prefix of every draft's. */
export const registryEstimateKey = (generation: number, draft?: { kind: string; name: string; version: number },
  includeJudge?: boolean) =>
  (draft === undefined ? ["llm-registry", "estimate", generation]
    : ["llm-registry", "estimate", generation, draft.kind, draft.name, draft.version, includeJudge === true]) as readonly unknown[];

const BUILD_DATE = /-\d{4}-\d{2}-\d{2}$/;

/** A model name as the price list knows it (core/model_prices): trimmed,
 *  any case, a trailing `-YYYY-MM-DD` build date ignored. Two names with
 *  the same key are the same model. */
export const modelKey = (model: string) => model.trim().toLowerCase().replace(BUILD_DATE, "");

/** A model's known list prices, [input, output] USD per 1M tokens, or null
 *  for an unknown model (looked up by `modelKey`, as the server does). */
export function listPrices(known: Record<string, number[]>, model: string): [number, number] | null {
  const key = modelKey(model);
  if (!Object.hasOwn(known, key)) return null;
  const hit = known[key];
  return Array.isArray(hit) && hit.length === 2 ? [hit[0], hit[1]] : null;
}

/** The context, or null when the caller is not an admin (a 403). */
export async function fetchRegistryContext(): Promise<RegistryContext | null> {
  try {
    return await getRegistryContext();
  } catch (error) {
    if (error instanceof ApiError && error.status === 403) return null;
    throw error;
  }
}

/** A server error or a dropped connection gets two more tries, close
 *  together, so one blip does not leave an admin without the section. A
 *  4xx is a settled answer (a 403 is data, above; a 401 means the session
 *  is over and lib/auth has already tried to renew it) and is not retried. */
export function retryContext(failureCount: number, error: unknown): boolean {
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false;
  return failureCount < 2;
}

/** `isAdmin` is false until the answer is in, and false on any failure:
 *  the section stays hidden rather than flashing in. */
export function useRegistryAccess() {
  const generation = useSessionGeneration();
  const context = useQuery({
    queryKey: registryContextKey(generation),
    queryFn: fetchRegistryContext,
    staleTime: Infinity,
    retry: retryContext,
    retryDelay: 300,
  });
  return {
    context: context.data ?? null,
    isAdmin: context.data?.is_admin === true,
    /** Settled: the user is known to be an admin or not (or the ask failed). */
    known: !context.isPending,
    error: context.error,
    retrying: context.isFetching,
    retry: () => void context.refetch(),
  };
}

/** The design system's states (components/ui StatusMark's `UiState`). */
export type GateState = "running" | "awaiting" | "failed" | "verified" | "neutral";

/** Where a draft stands at the gate, in a word and one of the UI states.
 *  A review-only operation's draft needs no eval, only the admin's review. */
export function gateLabel(draft: RegistryDraftSummary): { state: GateState; label: string } {
  const g = draft.gate;
  if (!g.eval_needed) return { state: "awaiting", label: "No eval: review" };
  if (g.latest_eval_id === null) return { state: "neutral", label: "Needs eval" };
  if (g.latest_eval_status === "queued" || g.latest_eval_status === "running") {
    return { state: "running", label: "Eval running" };
  }
  if (!g.passed) return { state: "failed", label: "Eval failed" };
  if (g.fresh === false) return { state: "awaiting", label: "Eval stale" };
  return { state: "verified", label: "Eval passed" };
}

/** "Prompt draft v4" / "Model draft v2". */
export const draftTitle = (draft: RegistryDraftSummary) =>
  `${draft.kind === "model" ? "Model" : "Prompt"} draft v${draft.version}`;

/** A draft the startup sync made because the prompt changed in code. */
export const isFromCode = (draft: RegistryDraftSummary) => draft.origin === "code";

/** The prompts an operation runs: each live one, and any drafted with
 *  nothing live yet. */
export const promptNames = (op: RegistryOperation) => [...new Set([
  ...op.prompts.map((p) => p.name),
  ...op.drafts.filter((d) => d.kind === "prompt").map((d) => d.name),
])];

/** A Langfuse trace's page, as `fdi-agent` prints it (`<ui>/trace/<id>`);
 *  null when Langfuse is off here, there is no trace, or the base is not an
 *  http(s) URL (a `javascript:` base must never become a link). */
export function langfuseTraceUrl(base: string | null | undefined, traceId: string | null | undefined): string | null {
  if (!base || !traceId) return null;
  try {
    const protocol = new URL(base).protocol;
    if (protocol !== "http:" && protocol !== "https:") return null;
  } catch {
    return null;
  }
  return `${base.replace(/\/+$/, "")}/trace/${encodeURIComponent(traceId)}`;
}

/** For each operation, the other operations that share each of its live
 *  prompts: `shared.get("research.turn")?.get("research")` -> ["research.plan"]. */
export function sharedPrompts(operations: RegistryOperation[]): Map<string, Map<string, string[]>> {
  const users = new Map<string, string[]>();
  for (const op of operations) {
    for (const p of op.prompts) users.set(p.name, [...(users.get(p.name) ?? []), op.operation]);
  }
  const out = new Map<string, Map<string, string[]>>();
  for (const op of operations) {
    const mine = new Map<string, string[]>();
    for (const p of op.prompts) {
      const others = (users.get(p.name) ?? []).filter((o) => o !== op.operation);
      if (others.length > 0) mine.set(p.name, others);
    }
    out.set(op.operation, mine);
  }
  return out;
}

// ------------------------------------------------- Unsaved edits (R6 editors)

/** Editors holding text not yet saved, by an id each editor picks. Module
 *  state, not React state: the operation list's links must ask before they
 *  navigate away from an editor they do not render. */
const unsaved = new Set<string>();
const unsavedListeners = new Set<() => void>();

export function setUnsavedEdits(id: string, dirty: boolean) {
  if (dirty === unsaved.has(id)) return;
  if (dirty) unsaved.add(id);
  else unsaved.delete(id);
  unsavedListeners.forEach((listener) => listener());
}

export const hasUnsavedEdits = () => unsaved.size > 0;

const onUnsavedChange = (listener: () => void) => {
  unsavedListeners.add(listener);
  return () => {
    unsavedListeners.delete(listener);
  };
};

/** Whether any editor on the page holds unsaved edits, as React state: what
 *  the gate's controls read, since approving (or evaluating) the saved draft
 *  while the editor holds something else is a footgun. */
export const useUnsavedEdits = () => useSyncExternalStore(onUnsavedChange, hasUnsavedEdits, () => false);

export const LEAVE_UNSAVED = "You have unsaved prompt or model edits. Leave them?";

/** True when it is fine to leave: nothing unsaved, or the admin said so. */
export const confirmLeave = () => !hasUnsavedEdits() || window.confirm(LEAVE_UNSAVED);
