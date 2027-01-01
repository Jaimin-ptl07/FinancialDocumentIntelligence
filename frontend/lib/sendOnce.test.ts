import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { retryExtraction, startExtraction } from "@/lib/api/v1client";
import { useSendOnce } from "./sendOnce";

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
