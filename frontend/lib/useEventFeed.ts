"use client";

/** React bindings for lib/sse: follow an Agent run's, or a Conversation's,
 *  events live, resuming after a reload or a dropped connection. */

import { useEffect, useState } from "react";

import { conversationEventsPath, runEventsPath } from "./api/v1client";
import { type FeedStatus, subscribeEvents } from "./sse";
import type { TimelineEvent } from "./timeline";

interface FeedState {
  key: string | null;
  events: TimelineEvent[];
  status: FeedStatus;
  problem: string | null;
}

const EMPTY: FeedState = { key: null, events: [], status: "connecting", problem: null };

/** Follow one feed. `normalise` turns the wire shape into a TimelineEvent
 *  (a run's events carry `seq` and no id; a Conversation's carry both). The
 *  stream replays from the start on mount, so a reload redraws everything,
 *  then stays live; a drop resumes from the last id held. */
function useFeed(
  key: string | null,
  path: string | null,
  normalise: (raw: Record<string, unknown>) => TimelineEvent,
): Omit<FeedState, "key"> {
  const [state, setState] = useState<FeedState>(EMPTY);

  useEffect(() => {
    if (!key || !path) return;
    const unsubscribe = subscribeEvents<Record<string, unknown>>({
      path,
      cursor: null,
      idOf: (raw) => normalise(raw).id,
      onEvent: (raw) =>
        setState((prev) => {
          const base = prev.key === key ? prev : { ...EMPTY, key };
          return { ...base, events: [...base.events, normalise(raw)] };
        }),
      onStatus: (status, detail) =>
        setState((prev) => {
          const base = prev.key === key ? prev : { ...EMPTY, key };
          return { ...base, status, problem: status === "error" ? (detail ?? null) : null };
        }),
    });
    return unsubscribe;
    // `normalise` is a module-level function per caller; key/path decide.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, path]);

  // A different feed than the one held: nothing of the old one shows.
  if (state.key !== key) return { events: [], status: key ? "connecting" : "finished", problem: null };
  return { events: state.events, status: state.status, problem: state.problem };
}

const normaliseRun = (runId: string) => (raw: Record<string, unknown>): TimelineEvent => ({
  id: String(raw.seq),
  run_id: typeof raw.run_id === "string" ? raw.run_id : runId,
  seq: Number(raw.seq),
  type: String(raw.type),
  payload: (raw.payload as Record<string, unknown>) ?? {},
  created_at: String(raw.created_at ?? ""),
});

const normaliseConversation = (raw: Record<string, unknown>): TimelineEvent => ({
  id: String(raw.id),
  run_id: String(raw.run_id),
  seq: Number(raw.seq),
  type: String(raw.type),
  payload: (raw.payload as Record<string, unknown>) ?? {},
  created_at: String(raw.created_at ?? ""),
});

/** One Agent run's events. `generation` re-subscribes when the run is
 *  dispatched again (a resume): a finished feed closes, a resumed run
 *  reopens it. */
export function useRunEvents(runId: string | null, generation = 1) {
  return useFeed(runId ? `run:${runId}:${generation}` : null, runId ? runEventsPath(runId) : null,
    normaliseRun(runId ?? ""));
}

/** Every run of a Conversation, in order -- the Conversation's whole
 *  timeline. `generation` re-subscribes after a new message is posted (a
 *  finished feed closes; a new run reopens it). */
export function useConversationEvents(conversationId: string | null, generation = 0) {
  return useFeed(
    conversationId ? `conversation:${conversationId}:${generation}` : null,
    conversationId ? conversationEventsPath(conversationId) : null,
    normaliseConversation,
  );
}

export const FEED_STATUS_LABEL: Record<FeedStatus, string> = {
  connecting: "Connecting",
  live: "Live",
  reconnecting: "Reconnecting — resuming where it left off",
  polling: "Live (polling)",
  finished: "Up to date",
  error: "Could not follow this run",
};
