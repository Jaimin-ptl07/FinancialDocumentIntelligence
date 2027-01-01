import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/auth";
import { retryExtraction, startExtraction, startRegistryEval } from "@/lib/api/v1client";
import { UNANSWERED_FOR_MS, useSendOnce } from "./sendOnce";

const setup = () => renderHook(() => useSendOnce()).result.current;

/** A server that answers as told, and the keys it was sent. */
function server(...answers: ("ok" | "lost")[]) {
  const keys: string[] = [];
  return {
    keys,
    send: async (key: string) => {
      keys.push(key);
      if (answers.shift() === "lost") throw new Error("timeout");
      return "started";
    },
  };
}

describe("useSendOnce", () => {
  it("sends the same key again after an answer that did not come", async () => {
    const sendOnce = setup();
    const { keys, send } = server("lost", "ok");
    await expect(sendOnce({ cost: 5 }, send)).rejects.toThrow("timeout");
    await expect(sendOnce({ cost: 5 }, send)).resolves.toBe("started");
    expect(keys[0]).toMatch(/^[0-9a-f-]{36}$/);
    expect(keys[1]).toBe(keys[0]);
  });

  it("sends one key for a double click", async () => {
    const sendOnce = setup();
    const { keys, send } = server();
    await Promise.all([sendOnce("run-1", send), sendOnce("run-1", send)]);
    expect(new Set(keys).size).toBe(1);
  });

  it("takes a new key once the first was answered", async () => {
    const sendOnce = setup();
    const { keys, send } = server();
    await sendOnce("run-1", send);
    await sendOnce("run-1", send);
    expect(keys[1]).not.toBe(keys[0]);
  });

  it("takes a new key for other content, as a cost that is accepted anew", async () => {
    const sendOnce = setup();
    const { keys, send } = server("lost", "ok");
    await expect(sendOnce({ cost: 5 }, send)).rejects.toThrow();
    await sendOnce({ cost: 7 }, send);
    expect(keys[1]).not.toBe(keys[0]);
  });

  const refused = (status: number, reason?: string) => new ApiError("refused", status, { reason });

  it.each([
    ["a refusal", refused(409, "cost_not_accepted")],
    ["a limit that is used up", refused(429, "daily_quota")],
  ])("takes a new key after %s: nothing was started", async (_what, error) => {
    const sendOnce = setup();
    const { keys, send } = server();
    await expect(sendOnce("run-1", async (key) => { await send(key); throw error; })).rejects.toBe(error);
    await sendOnce("run-1", send);
    expect(keys[1]).not.toBe(keys[0]);
  });

  it.each([
    ["the first is still being worked on", refused(409, "request_in_progress")],
    ["the session ended", refused(401)],
    ["the request took too long", refused(408)],
    ["the server failed", refused(502)],
  ])("keeps the key when %s", async (_what, error) => {
    const sendOnce = setup();
    const { keys, send } = server();
    await expect(sendOnce("run-1", async (key) => { await send(key); throw error; })).rejects.toBe(error);
    await sendOnce("run-1", send);
    expect(keys[1]).toBe(keys[0]);
  });

  it("forgets a key some minutes after it last failed: a press then is another action", async () => {
    vi.useFakeTimers();
    try {
      const sendOnce = setup();
      const { keys, send } = server("lost", "lost", "ok");
      await expect(sendOnce("run-1", send)).rejects.toThrow();
      vi.advanceTimersByTime(UNANSWERED_FOR_MS - 1);
      await expect(sendOnce("run-1", send)).rejects.toThrow();
      vi.advanceTimersByTime(UNANSWERED_FOR_MS);
      await sendOnce("run-1", send);
      expect(keys[1]).toBe(keys[0]);
      expect(keys[2]).not.toBe(keys[0]);
    } finally {
      vi.useRealTimers();
    }
  });

  describe("when the first request hangs for longer than that", () => {
    beforeEach(() => void vi.useFakeTimers());
    afterEach(() => void vi.useRealTimers());

    it("counts the minutes from its failure", async () => {
      const sendOnce = setup();
      const { keys, send } = server();
      const hangs = async (key: string) => {
        keys.push(key);
        vi.advanceTimersByTime(UNANSWERED_FOR_MS * 2);
        throw new Error("the connection was silent");
      };
      await expect(sendOnce("run-1", hangs)).rejects.toThrow("silent");
      await sendOnce("run-1", send);
      expect(keys[1]).toBe(keys[0]);
    });

    it("keeps the key while it is under way, also after another press failed", async () => {
      const sendOnce = setup();
      const { keys, send } = server("lost", "ok");
      let answer = () => {};
      const first = sendOnce("run-1", (key) => {
        keys.push(key);
        return new Promise<void>((resolve) => { answer = resolve; });
      });
      await expect(sendOnce("run-1", send)).rejects.toThrow();
      vi.advanceTimersByTime(UNANSWERED_FOR_MS * 2);
      await sendOnce("run-1", send);
      answer();
      await first;
      expect(new Set(keys).size).toBe(1);
    });
  });

  it("works where the page is not served over https", async () => {
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    const { keys, send } = server();
    await setup()("run-1", send);
    expect(keys[0]).toMatch(/^[0-9a-f]{32}$/);
  });

  afterEach(() => vi.unstubAllGlobals());
});

describe("the client", () => {
  it("says why the eval of a draft was refused, so its key is kept while it is worked on", async () => {
    const problem = { detail: "Send it again in a moment.", reason: "request_in_progress" };
    vi.stubGlobal("fetch", vi.fn<typeof globalThis.fetch>(async () => Response.json(problem, { status: 409 })));
    await expect(startRegistryEval("prompt", "research", false, "key-1")).rejects.toMatchObject({
      status: 409, message: expect.stringContaining(problem.detail), problem,
    });
    vi.unstubAllGlobals();
  });

  it("sends the key as a header, beside the others", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(async () => Response.json({ run_id: "r" }));
    vi.stubGlobal("fetch", fetch);
    await startExtraction({ schema_id: "s", report_ids: ["d"], force_field_ids: [], use_draft: false }, "key-1");
    await retryExtraction("r", "key-2");
    const sent = fetch.mock.calls.map(([, init]) => new Headers(init?.headers));
    expect(sent.map((h) => h.get("idempotency-key"))).toEqual(["key-1", "key-2"]);
    expect(sent[0].get("content-type")).toBe("application/json");
    vi.unstubAllGlobals();
  });
});
