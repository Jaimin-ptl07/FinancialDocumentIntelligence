"use client";

/** What happens to a Report (E2 spec §9): how often its status is worth asking
 *  for, and its Retry. The words are the API's; nothing here knows a screen. */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import type { Processing, RetryRequest } from "./api/schema";
import { getProcessing, retryProcessing } from "./api/v1client";
import { ApiError } from "./auth";
import { useSendOnce } from "./sendOnce";

const WHILE_RUNNING = 2_000;
const WHILE_WAITING = 15_000;
/** After a request that failed. */
export const AFTER_FAILURE = WHILE_WAITING;

/** Nobody has asked for this Report to be processed: it waits for no one. */
export const neverStarted = (p: Processing) => p.state === "waiting" && p.step === null;

const SETTLED: readonly Processing["state"][] = ["finished", "with_gaps", "stopped"];

/** Whether the status changes by itself. */
export const isMoving = (p: Processing) => !SETTLED.includes(p.state) && !neverStarted(p);

/** How long to wait before asking again, in ms; false: nothing will change. */
export function pollInterval(p: Processing): number | false {
  if (!isMoving(p)) return false;
  return p.state === "processing" || (p.state === "waiting" && !p.ahead) ? WHILE_RUNNING : WHILE_WAITING;
}

/** The same for a list that one request brings, at most once per `fastest` ms. */
export function listPollInterval(list: readonly Processing[], fastest: number): number | false {
  const wanted = list.map(pollInterval).filter((ms) => ms !== false);
  return wanted.length > 0 ? Math.max(fastest, Math.min(...wanted)) : false;
}

const processingKey = (docId: string) => ["processing", docId] as const;

export const isGone = (error: unknown) => error instanceof ApiError && error.status === 404;

/** One Report's status, followed for as long as it moves. For a list, use the
 *  `processing` that each of its Reports carries. A hidden tab asks nothing. */
export function useProcessing(docId: string, { enabled = true }: { enabled?: boolean } = {}) {
  const query = useQuery({
    queryKey: processingKey(docId),
    queryFn: () => getProcessing(docId),
    enabled,
    refetchInterval: ({ state }) => {
      const interval = state.data && !isGone(state.error) ? pollInterval(state.data) : false;
      return interval && state.status === "error" ? AFTER_FAILURE : interval;
    },
  });
  return { ...query, gone: isGone(query.error) };
}

/** Puts a status the API has just given in place of the one `useProcessing` holds. */
export function useSetProcessing(docId: string) {
  const client = useQueryClient();
  return async (processing: Processing) => {
    // An older answer may still be on its way, and would undo this one.
    await client.cancelQueries({ queryKey: processingKey(docId) });
    client.setQueryData(processingKey(docId), processing);
  };
}

/** What a Retry costs, as a person is shown it. `inr` null: it cannot be told. */
export interface RetryOffer {
  inr: number | null;
  basis: string | null;
}

export const offerOf = (p: Processing): RetryOffer => ({ inr: p.retry_cost_inr, basis: p.retry_cost_basis });

export type RetryProblem =
  | "used_up" | "gone" | "starting" | "failed" | "unknown"
  /** A Batch holds the Report, or would have to pay. */
  | "in_batch"
  /** The Batch that is to pay has no money left. */
  | "spending_limit";

/** `said`: the API's own words. `moreNeededInr`: what the Batch's limit lacks. */
export interface RetryRefusal {
  problem: RetryProblem;
  said?: string;
  moreNeededInr?: number;
}

type RetryOutcome =
  | { kind: "status"; processing: Processing }
  | { kind: "cost_changed"; processing: Processing }
  | ({ kind: "problem" } & RetryRefusal);

/** Where a Retry is sent, and where the Report's status is read then: for the
 *  Report itself, or for the Batch that pays for it. */
export interface RetryRoute {
  send: (agreed: RetryRequest, key: string) => Promise<Processing>;
  read: () => Promise<Processing>;
}

const ownRoute = (docId: string): RetryRoute => ({
  send: (agreed, key) => retryProcessing(docId, agreed, key),
  read: () => getProcessing(docId),
});

/** One press of Retry, having accepted `offer`, and what came of it. */
async function sendRetry(
  sendOnce: ReturnType<typeof useSendOnce>, route: RetryRoute, docId: string, offer: RetryOffer, before: Processing,
): Promise<RetryOutcome> {
  const agreed = offer.inr === null ? { accept_unknown_cost: true } : { accepted_cost_inr: offer.inr };
  // What the Report's last attempt left behind tells this press from one after the next.
  const action = [docId, agreed, before.state, before.cost_inr, before.steps, before.gaps];
  let inBatch: string | undefined;
  try {
    return { kind: "status", processing: await sendOnce(action, (key) => route.send(agreed, key)) };
  } catch (error) {
    if (isGone(error)) return { kind: "problem", problem: "gone" };
    const status = error instanceof ApiError ? error.status : null;
    if (status === 429) return { kind: "problem", problem: "used_up" };
    if (status !== 409) return howItWent(route);
    const conflict = (error as ApiError).problem as
      | { reason?: string; detail?: string; processing?: Processing; more_needed_inr?: number }
      | undefined;
    if (conflict?.reason === "request_in_progress") return { kind: "problem", problem: "starting" };
    if (conflict?.reason === "cost_not_accepted" && conflict.processing) {
      return { kind: "cost_changed", processing: conflict.processing };
    }
    if (conflict?.reason === "spending_limit") {
      return { kind: "problem", problem: "spending_limit", moreNeededInr: conflict.more_needed_inr };
    }
    if (conflict?.reason === "in_batch") inBatch = conflict.detail;
  }
  // It is being processed, or has nothing to retry any more: show how things are.
  try {
    const processing = await route.read();
    // Where Retry is still offered, the status does not say why it was refused.
    return inBatch && processing.can_retry
      ? { kind: "problem", problem: "in_batch", said: inBatch }
      : { kind: "status", processing };
  } catch (error) {
    return { kind: "problem", problem: isGone(error) ? "gone" : "failed" };
  }
}

/** The Retry failed, or only its answer was lost: the status tells which. */
async function howItWent(route: RetryRoute): Promise<RetryOutcome> {
  try {
    const processing = await route.read();
    return processing.can_retry ? { kind: "problem", problem: "failed" } : { kind: "status", processing };
  } catch (error) {
    return { kind: "problem", problem: isGone(error) ? "gone" : "unknown" };
  }
}

/** Sends a Retry, one at a time however often it is pressed. Null: one was under way. */
export function useRetry(docId: string, processing: Processing, route: RetryRoute = ownRoute(docId)) {
  // Goes with the Retry button, which is not there while the Report is processed: so a
  // Report that stops again is retried with a new key.
  const sendOnce = useSendOnce();
  const [pending, setPending] = useState(false);
  const underWay = useRef(false);
  const retry = async (offer: RetryOffer): Promise<RetryOutcome | null> => {
    if (underWay.current) return null;
    underWay.current = true;
    setPending(true);
    try {
      return await sendRetry(sendOnce, route, docId, offer, processing);
    } finally {
      underWay.current = false;
      setPending(false);
    }
  };
  return { retry, pending };
}
