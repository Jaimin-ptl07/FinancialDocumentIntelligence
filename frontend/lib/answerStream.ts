/** A Conversation's answers as they stream (UX3, #84, ADR-0019).
 *
 *  The backend streams an answer only after the answer policy has passed it
 *  (ADR-0012): `answer.delta` events carry pieces of the very text that will
 *  be stored, and `answer.completed` carries the stored message itself
 *  (Claims, not-verified list and citations). Until `answer.completed`
 *  arrives, the streamed text is shown as *in progress* -- its Claims and
 *  citations are not known yet, so nothing in it is marked verified.
 *
 *  Pure and idempotent: the same events, in any delivery order and with any
 *  duplicates, fold to the same state, so a reload that replays the stream
 *  from the start, or a reconnect that resumes it, draws exactly the same
 *  thread. */

import type { Message } from "./api/schema";
import type { TimelineEvent } from "./timeline";

export type StreamPhase = "waiting" | "streaming" | "completed" | "failed" | "cancelled";

export interface RunAnswer {
  runId: string;
  phase: StreamPhase;
  /** The attempt being streamed: a retried step streams again under a new
   *  id, and only the latest attempt is kept. */
  answerId: string | null;
  /** The highest event seq of that attempt. An attempt's pieces are written
   *  in one transaction, so a newer attempt's pieces all come after it. */
  answerSeq: number;
  /** answer | clarification | refusal, as the deltas announce it. */
  kind: string | null;
  /** Pieces by index; a hole is a piece not delivered yet. */
  pieces: (string | undefined)[];
  count: number;
  /** The contiguous text received so far (pieces 0..k with no hole). */
  text: string;
  /** The stored message, once `answer.completed` delivered it. */
  message: Message | null;
  messageId: string | null;
  /** The run reached a terminal event (completed, failed or cancelled). */
  ended: boolean;
}

export interface StreamState {
  /** Every event id folded in: a duplicate is ignored. */
  seen: Record<string, true>;
  runs: Record<string, RunAnswer>;
}

export const EMPTY_STREAM: StreamState = { seen: {}, runs: {} };

const fresh = (runId: string): RunAnswer => ({
  runId,
  phase: "waiting",
  answerId: null,
  answerSeq: 0,
  kind: null,
  pieces: [],
  count: 0,
  text: "",
  message: null,
  messageId: null,
  ended: false,
});

const contiguous = (pieces: readonly (string | undefined)[]) => {
  let out = "";
  for (const p of pieces) {
    if (p === undefined) break;
    out += p;
  }
  return out;
};

const isMessage = (value: unknown): value is Message =>
  typeof value === "object" &&
  value !== null &&
  typeof (value as Record<string, unknown>).message_id === "string" &&
  typeof (value as Record<string, unknown>).text === "string";

/** Fold one event into the state. Events other than `answer.*` and a run's
 *  terminal events leave it unchanged (the activity view reads those). */
export function reduceStream(state: StreamState, event: TimelineEvent): StreamState {
  if (state.seen[event.id]) return state;
  const seen = { ...state.seen, [event.id]: true as const };
  const prev = state.runs[event.run_id] ?? fresh(event.run_id);
  const p = event.payload ?? {};
  let next: RunAnswer | null = null;

  switch (event.type) {
    case "answer.delta": {
      // The stored message is final: a late piece never overrides it.
      if (prev.phase === "completed" || prev.phase === "failed" || prev.phase === "cancelled") break;
      const answerId = typeof p.answer_id === "string" ? p.answer_id : null;
      const index = typeof p.index === "number" ? p.index : Number(p.index);
      const count = typeof p.count === "number" ? p.count : Number(p.count);
      const text = typeof p.text === "string" ? p.text : null;
      if (!answerId || !Number.isInteger(index) || index < 0 || text === null) break;
      // A new attempt replaces the old one; pieces of an older attempt
      // arriving late are dropped.
      const restart = prev.answerId !== answerId;
      if (restart && prev.answerId !== null && event.seq < prev.answerSeq) break;
      if (!restart && prev.pieces[index] !== undefined) break;
      const pieces = restart ? [] : [...prev.pieces];
      pieces[index] = text;
      next = {
        ...prev,
        phase: "streaming",
        answerId,
        answerSeq: Math.max(restart ? 0 : prev.answerSeq, event.seq),
        kind: typeof p.kind === "string" ? p.kind : prev.kind,
        pieces,
        count: Number.isFinite(count) && count > 0 ? count : Math.max(prev.count, index + 1),
        text: contiguous(pieces),
      };
      break;
    }
    case "answer.completed": {
      const message = isMessage(p.message) ? p.message : null;
      next = {
        ...prev,
        phase: "completed",
        kind: typeof p.kind === "string" ? p.kind : prev.kind,
        message,
        messageId: typeof p.message_id === "string" ? p.message_id : (message?.message_id ?? null),
        text: message ? message.text : prev.text,
      };
      break;
    }
    case "run.failed":
    case "run.cancelled": {
      if (prev.phase === "completed") {
        next = { ...prev, ended: true };
        break;
      }
      // Nothing was stored as an answer: what streamed is withdrawn; the
      // thread shows the run's own notice instead.
      next = { ...prev, ended: true, phase: event.type === "run.failed" ? "failed" : "cancelled", pieces: [], text: "" };
      break;
    }
    case "run.completed": {
      next = { ...prev, ended: true };
      break;
    }
    case "run.queued":
    case "run.started":
    case "run.resumed": {
      if (state.runs[event.run_id]) break;
      next = prev;
      break;
    }
    default:
      break;
  }
  return next ? { seen, runs: { ...state.runs, [event.run_id]: next } } : { ...state, seen };
}

/** Every event folded, in the order given. */
export const streamFromEvents = (events: readonly TimelineEvent[], start: StreamState = EMPTY_STREAM) =>
  events.reduce(reduceStream, start);

/** True while an answer is arriving but not yet stored. */
export const isProvisional = (answer: RunAnswer | undefined) =>
  Boolean(answer && answer.phase === "streaming" && answer.text);
