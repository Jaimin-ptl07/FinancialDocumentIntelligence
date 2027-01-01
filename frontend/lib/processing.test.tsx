import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { processingIn } from "@/test/fixtures";
import { V1 } from "@/test/render";
import { server } from "@/test/setup";
import { isMoving, listPollInterval, pollInterval, useProcessing } from "./processing";

const neverStarted = processingIn("waiting", { step: null, ahead: null, message: "Processing has not been started" });

describe("pollInterval", () => {
  it.each([
    ["processing", processingIn("processing"), 2_000],
    ["next in line", processingIn("waiting", { ahead: null }), 2_000],
    ["behind other Reports", processingIn("waiting"), 15_000],
    ["retrying", processingIn("retrying"), 15_000],
    ["waiting for a service", processingIn("waiting_for_service"), 15_000],
    ["finished", processingIn("finished"), false],
    ["with gaps", processingIn("with_gaps"), false],
    ["stopped", processingIn("stopped"), false],
    ["never started", neverStarted, false],
  ] as const)("%s", (_, processing, expected) => {
    expect(pollInterval(processing)).toBe(expected);
    expect(isMoving(processing)).toBe(expected !== false);
  });

  it("asks for a whole list as often as its fastest Report needs, and no oftener than the list allows", () => {
    expect(listPollInterval([processingIn("finished"), processingIn("retrying"), processingIn("processing")], 5_000)).toBe(5_000);
    expect(listPollInterval([processingIn("finished"), processingIn("retrying")], 5_000)).toBe(15_000);
    expect(listPollInterval([processingIn("finished"), processingIn("stopped")], 5_000)).toBe(false);
    expect(listPollInterval([], 5_000)).toBe(false);
  });
});

const realTimeout = setTimeout;

describe("useProcessing", () => {
  let asked = 0;
  let answer: () => Promise<Response> | Response;

  beforeEach(() => {
    asked = 0;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server.use(
      http.get(`${V1}/reports/d1/processing`, () => {
        asked += 1;
        return answer();
      }),
    );
  });
  afterEach(() => {
    vi.useRealTimers();
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  });

  const mount = () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return renderHook(() => useProcessing("d1"), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
  };
  /** Lets answers arrive, in real time. */
  const until = async (check: () => void) => {
    for (let tries = 0; ; tries += 1) {
      try {
        return check();
      } catch (error) {
        if (tries === 200) throw error;
        await act(() => new Promise<void>((resolve) => realTimeout(resolve, 10)));
      }
    }
  };
  const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

  it("asks again while the Report moves, and stops once it is settled", async () => {
    let now = processingIn("processing");
    answer = () => HttpResponse.json(now);
    const { result } = mount();
    await until(() => expect(result.current.data?.state).toBe("processing"));
    now = processingIn("finished");
    await pass(2_100);
    await until(() => expect(result.current.data?.state).toBe("finished"));
    const then = asked;
    await pass(60_000);
    expect(asked).toBe(then);
  });

  it("does not ask again while an answer is still on its way", async () => {
    let finish: (r: Response) => void = () => undefined;
    answer = () => HttpResponse.json(processingIn("processing"));
    const { result } = mount();
    await until(() => expect(result.current.data).toBeDefined());
    answer = () => new Promise<Response>((resolve) => (finish = resolve));
    await pass(2_100);
    await until(() => expect(asked).toBe(2));
    await pass(20_000);
    expect(asked).toBe(2);
    finish(HttpResponse.json(processingIn("finished")));
    await until(() => expect(result.current.data?.state).toBe("finished"));
  });

  it("asks nothing while the tab is hidden", async () => {
    answer = () => HttpResponse.json(processingIn("processing"));
    const { result } = mount();
    await until(() => expect(result.current.data).toBeDefined());
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    const then = asked;
    await pass(30_000);
    expect(asked).toBe(then);
  });

  it("asks less often when the API fails, and keeps what it knew", async () => {
    answer = () => HttpResponse.json(processingIn("processing"));
    const { result } = mount();
    await until(() => expect(result.current.data).toBeDefined());
    answer = () => HttpResponse.json({ detail: "down" }, { status: 503 });
    await pass(2_100);
    await until(() => expect(result.current.isError).toBe(true));
    const then = asked;
    await pass(10_000);
    expect(asked).toBe(then);
    expect(result.current.data?.state).toBe("processing");
    answer = () => HttpResponse.json(processingIn("finished"));
    await pass(6_000);
    await until(() => expect(result.current.data?.state).toBe("finished"));
  });
});
