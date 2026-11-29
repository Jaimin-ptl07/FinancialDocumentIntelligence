import { describe, expect, it } from "vitest";

/** The test environment mixes two realms: jsdom supplies `AbortController`,
 *  Node supplies `fetch`/`Request`. lib/sse.ts passes its own signal to fetch,
 *  so if Node's fetch refuses jsdom's signal every SSE test fails -- under
 *  Node 24 in CI they did, while Node 21 accepted it. This pins the seam so
 *  the failure names itself instead of surfacing as SSE timeouts. */
describe("test environment", () => {
  it("lets fetch take the environment's AbortSignal", () => {
    const controller = new AbortController();
    let error: unknown = null;
    try {
      new Request("http://localhost:8000/probe", { signal: controller.signal });
    } catch (e) {
      error = e;
    }
    expect(error).toBeNull();
  });
});
