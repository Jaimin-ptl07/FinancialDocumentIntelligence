"use client";

/** Batches (E2 spec §7): how often one is worth asking for, its money, and the
 *  changes an admin makes to it. */

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import type { Batch, BatchDetail, BatchReport, Processing } from "./api/schema";
import { getBatch, listBatches } from "./api/v1client";
import { ApiError } from "./auth";
import { useSessionGeneration } from "./llmRegistry";
import { AFTER_FAILURE, isGone, isMoving, listPollInterval } from "./processing";

export const PAGE_SIZE = 50;

const WHILE_MOVING = 5_000;
const WHILE_WAITING = 15_000;

const LIST_KEY = ["processing", "batches"] as const;
const batchKey = (batchId: string) => ["processing", "batch", batchId] as const;

// -------------------------------------------------------- what became of them

export const reportCount = (b: Pick<Batch, "outcomes">) => Object.values(b.outcomes).reduce((sum, n) => sum + n, 0);

const AT_WORK: readonly Processing["state"][] = ["processing", "retrying", "waiting_for_service"];

/** How many Reports ended how. `shown`: the Reports that are known one by one.
 *  Only if that is all of them can those at work be told from those that wait. */
export function countsOf(b: Pick<Batch, "outcomes">, shown: readonly BatchReport[] = []): [label: string, n: number][] {
  const { complete, with_gaps, stopped, unfinished, cancelled } = b.outcomes;
  const open = shown.filter((r) => r.outcome === null);
  const atWork = open.filter((r) => r.processing && AT_WORK.includes(r.processing.state)).length;
  return [
    ["Finished", complete],
    ["With gaps", with_gaps],
    ["Stopped", stopped],
    ...(shown.length === reportCount(b)
      ? ([["Processing", atWork], ["Waiting", unfinished - atWork]] satisfies [string, number][])
      : ([["Not finished", unfinished]] satisfies [string, number][])),
    ...(cancelled > 0 ? ([["Deleted", cancelled]] satisfies [string, number][]) : []),
  ];
}

// -------------------------------------------------------------------- polling

/** Nothing of it starts before somebody starts or resumes the Batch. */
const isHeld = (p: Processing) => p.state === "waiting" && p.ahead === null;

/** How long to wait before asking again, in ms; false: nothing will change. */
export function batchPollInterval(b: BatchDetail): number | false {
  if (b.status === "draft") return false;
  const shown = b.reports.map((r) => r.processing).filter((p) => p !== null);
  // Also of a finished one: a Report may be retried from its own page.
  if (b.status === "finished") return listPollInterval(shown, WHILE_MOVING);
  if (b.status === "running") return listPollInterval(shown, WHILE_MOVING) || WHILE_WAITING;
  const goingOn = shown.filter((p) => isMoving(p) && !isHeld(p));
  if (goingOn.length > 0) return listPollInterval(goingOn, WHILE_MOVING);
  return shown.length < reportCount(b) - b.outcomes.cancelled ? WHILE_WAITING : false;
}

/** One page of the Batches, newest first. */
export function useBatches(offset: number) {
  const generation = useSessionGeneration();
  return useQuery({
    queryKey: [...LIST_KEY, generation, offset],
    queryFn: () => listBatches(PAGE_SIZE, offset),
    placeholderData: keepPreviousData,
    refetchInterval: ({ state }) =>
      state.status === "error" ? AFTER_FAILURE
        : state.data?.batches.some((b) => b.status === "running") ? WHILE_WAITING : false,
  });
}

/** A Batch with one page of its Reports, followed for as long as it moves. */
export function useBatch(batchId: string, offset: number) {
  const generation = useSessionGeneration();
  const query = useQuery({
    queryKey: [...batchKey(batchId), generation, offset],
    queryFn: () => getBatch(batchId, PAGE_SIZE, offset),
    placeholderData: keepPreviousData,
    refetchInterval: ({ state }) => {
      if (isGone(state.error)) return false;
      return state.status === "error" ? AFTER_FAILURE : state.data ? batchPollInterval(state.data) : false;
    },
  });
  return { ...query, gone: isGone(query.error) };
}

/** Puts what an answer said in place of what is shown, and reads all of it again. */
export function useBatchCache(batchId: string) {
  const client = useQueryClient();
  const change = async (next: (shown: BatchDetail) => BatchDetail) => {
    // An older answer may still be on its way, and would undo this one.
    await client.cancelQueries({ queryKey: batchKey(batchId) });
    client.setQueriesData<BatchDetail>({ queryKey: batchKey(batchId) }, (shown) => shown && next(shown));
    readAgain();
  };
  const readAgain = () => {
    void client.invalidateQueries({ queryKey: batchKey(batchId) });
    void client.invalidateQueries({ queryKey: LIST_KEY });
  };
  return {
    readAgain,
    // The answer has the first page of its Reports, and another may be shown.
    setBatch: (batch: BatchDetail) => change((shown) => ({ ...batch, reports: shown.reports })),
    setProcessing: (docId: string, processing: Processing) =>
      change((shown) => ({
        ...shown,
        reports: shown.reports.map((r) => (r.doc_id === docId ? { ...r, processing } : r)),
      })),
  };
}

// -------------------------------------------------------------------- changes

/** What the API itself says of a refusal, without the address and the number. */
export function wordsOf(error: unknown): string | null {
  if (!(error instanceof ApiError) || error.status >= 500) return null;
  const detail = (error.problem as { detail?: unknown } | undefined)?.detail;
  return typeof detail === "string" ? detail : null;
}

/** One change of a Batch at a time, however often a button is pressed. */
export function useBatchAction(batchId: string) {
  const cache = useBatchCache(batchId);
  const underWay = useRef(false);
  const [pending, setPending] = useState<string | null>(null);
  /** Null: one was under way. Throws what the request did, after the Batch is read again. */
  const act = async (name: string, send: () => Promise<BatchDetail>): Promise<BatchDetail | null> => {
    if (underWay.current) return null;
    underWay.current = true;
    setPending(name);
    try {
      const next = await send();
      await cache.setBatch(next);
      return next;
    } catch (error) {
      cache.readAgain();
      throw error;
    } finally {
      underWay.current = false;
      setPending(null);
    }
  };
  return { act, pending };
}

// ---------------------------------------------------------------------- money

/** As the API takes it: above 0, with at most 8 digits before the point and 4 after. */
const AMOUNT = /^\d{1,8}(\.\d{1,4})?$/;

/** "₹ 5,000.50" as 5000.5; null for anything that cannot be a limit. */
export function parseInr(text: string): number | null {
  const plain = text.replace(/^\s*(?:₹|INR|Rs\.?)/i, "").replace(/[\s,]/g, "");
  return AMOUNT.test(plain) && Number(plain) > 0 ? Number(plain) : null;
}

/** The limit with which the Batch can go on, in whole paise; null if it can already. */
export function enoughLimit(
  b: Pick<Batch, "spending_limit_inr" | "more_needed_inr">, moreNeededInr: number | null | undefined = b.more_needed_inr,
): number | null {
  if (!moreNeededInr) return null;
  // To four places first: 100.1 + 0.2 is a little more than 100.3.
  const places = Number(((b.spending_limit_inr + moreNeededInr) * 100).toFixed(2));
  return Math.ceil(places) / 100;
}
