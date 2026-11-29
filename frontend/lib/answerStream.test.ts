import { describe, expect, it } from "vitest";

import { EMPTY_STREAM, isProvisional, reduceStream, streamFromEvents } from "./answerStream";
import type { TimelineEvent } from "./timeline";

let seq = 0;
const ev = (type: string, payload: Record<string, unknown> = {}, run_id = "r1", s?: number): TimelineEvent => {
  const n = s ?? ++seq;
  return { id: `${run_id}:${n}`, run_id, seq: n, type, payload, created_at: "" };
};
const delta = (index: number, text: string, count = 3, answer_id = "a1", run = "r1", s?: number) =>
  ev("answer.delta", { answer_id, index, count, kind: "answer", text }, run, s);

const message = {
  message_id: "m2", seq: 2, role: "assistant", kind: "answer", text: "Revenue was ₹2,67,021 crore [1].",
  run_id: "r1", run_status: "completed", claims: [], not_verified: [], citations: [], scope: null,
  created_at: "",
};

describe("the answer stream", () => {
  it("assembles deltas into the text so far, marked provisional", () => {
    const state = streamFromEvents([ev("run.started"), delta(0, "Revenue was "), delta(1, "₹2,67,021 crore ")]);
    const answer = state.runs.r1;
    expect(answer.phase).toBe("streaming");
    expect(answer.text).toBe("Revenue was ₹2,67,021 crore ");
    expect(isProvisional(answer)).toBe(true);
  });

  it("shows only the contiguous prefix when a piece arrives out of order", () => {
    const state = streamFromEvents([delta(0, "A "), delta(2, "C")]);
    expect(state.runs.r1.text).toBe("A ");
    const filled = reduceStream(state, delta(1, "B "));
    expect(filled.runs.r1.text).toBe("A B C");
  });

  it("replaces the streamed text with the stored message on completion", () => {
    const state = streamFromEvents([
      delta(0, "Revenue was "),
      ev("answer.completed", { message_id: "m2", kind: "answer", message }),
    ]);
    const answer = state.runs.r1;
    expect(answer.phase).toBe("completed");
    expect(answer.message?.message_id).toBe("m2");
    expect(answer.text).toBe(message.text);
    expect(isProvisional(answer)).toBe(false);
  });

  it("never lets a late delta override the stored message", () => {
    const done = streamFromEvents([ev("answer.completed", { message_id: "m2", message })]);
    const after = reduceStream(done, delta(0, "stale"));
    expect(after.runs.r1.text).toBe(message.text);
    expect(after.runs.r1.phase).toBe("completed");
  });

  it("ignores a duplicated event (a resumed stream re-sending its last id)", () => {
    const first = delta(0, "Once ", 2, "a1", "r1", 50);
    const state = streamFromEvents([first, first, { ...first }]);
    expect(state.runs.r1.text).toBe("Once ");
    expect(reduceStream(state, first)).toBe(state);
  });

  it("resumes: a replay from the start folds to the same state", () => {
    const events = [ev("run.started"), delta(0, "X "), delta(1, "Y ", 3), delta(2, "Z", 3)];
    const live = streamFromEvents(events.slice(0, 2));
    const resumed = streamFromEvents(events.slice(2), live);
    const replayed = streamFromEvents([...events, ...events]);
    expect(resumed.runs.r1.text).toBe("X Y Z");
    expect(replayed.runs.r1).toEqual(resumed.runs.r1);
  });

  it("keeps only the latest attempt when a step streams again", () => {
    const old0 = delta(0, "old ", 2, "a1", "r1", 10);
    const old1 = delta(1, "late-old", 2, "a1", "r1", 11);
    const new0 = delta(0, "new ", 2, "a2", "r1", 20);
    const new1 = delta(1, "end", 2, "a2", "r1", 21);
    // The old attempt's last piece arrives after the new attempt began: dropped.
    const state = streamFromEvents([old0, new0, old1]);
    expect(state.runs.r1.answerId).toBe("a2");
    expect(state.runs.r1.text).toBe("new ");
    expect(streamFromEvents([old0, old1, new0, new1]).runs.r1.text).toBe("new end");
  });

  it("withdraws streamed text when the run fails or is cancelled", () => {
    const failed = streamFromEvents([delta(0, "Revenue "), ev("run.failed", { error: "boom" })]);
    expect(failed.runs.r1.phase).toBe("failed");
    expect(failed.runs.r1.text).toBe("");
    const cancelled = streamFromEvents([delta(0, "Revenue ", 3, "a1", "r2"), ev("run.cancelled", {}, "r2")]);
    expect(cancelled.runs.r2.phase).toBe("cancelled");
  });

  it("keeps runs apart and ignores events it does not read", () => {
    const state = streamFromEvents([delta(0, "one", 1, "a", "r1"), ev("tool.started", { tool: "x" }, "r2"), delta(0, "two", 1, "b", "r3")]);
    expect(state.runs.r1.text).toBe("one");
    expect(state.runs.r3.text).toBe("two");
    expect(state.runs.r2).toBeUndefined();
    expect(EMPTY_STREAM.runs).toEqual({});
  });
});
