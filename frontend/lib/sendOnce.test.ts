import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/auth";
import { retryExtraction, startExtraction } from "@/lib/api/v1client";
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
    ["the server failed", refused(502)],
  ])("keeps the key when %s", async (_what, error) => {
    const sendOnce = setup();
    const { keys, send } = server();
    await expect(sendOnce("run-1", async (key) => { await send(key); throw error; })).rejects.toBe(error);
    await sendOnce("run-1", send);
    expect(keys[1]).toBe(keys[0]);
  });

  it("forgets a key that was not answered for some minutes: a press then is another action", async () => {
    vi.useFakeTimers();
    try {
      const sendOnce = setup();
      const { keys, send } = server("lost", "lost", "ok");
      await expect(sendOnce("run-1", send)).rejects.toThrow();
      vi.advanceTimersByTime(UNANSWERED_FOR_MS - 1);
      await expect(sendOnce("run-1", send)).rejects.toThrow();
      vi.advanceTimersByTime(1);
      await sendOnce("run-1", send);
      expect(keys[1]).toBe(keys[0]);
      expect(keys[2]).not.toBe(keys[0]);
    } finally {
      vi.useRealTimers();
    }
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
