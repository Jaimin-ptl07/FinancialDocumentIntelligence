import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { batchDetail, batchReport } from "@/test/batchFixtures";
import { processingIn } from "@/test/fixtures";
import { V1 } from "@/test/render";
import { server } from "@/test/setup";
import { useBatch } from "./batches";

const realTimeout = setTimeout;
const running = batchDetail([batchReport(1, { processing: processingIn("processing") })], { status: "running" });
let asked = 0;
let answer: () => Response;

const visible = (value: string) => Object.defineProperty(document, "visibilityState", { configurable: true, value });

beforeEach(() => {
  asked = 0;
  answer = () => HttpResponse.json(running);
  vi.useFakeTimers({ shouldAdvanceTime: true });
  server.use(http.get(`${V1}/batches/b1`, () => { asked += 1; return answer(); }));
});
afterEach(() => {
  vi.useRealTimers();
  visible("visible");
});

const mount = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderHook(() => useBatch("b1", 0), {
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  }).result;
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

it("asks nothing while the tab is hidden", async () => {
  const shown = mount();
  await until(() => expect(shown.current.data).toBeDefined());
  visible("hidden");
  const then = asked;
  await pass(60_000);
  expect(asked).toBe(then);
});

it("asks less often after a failure, and keeps what it knew", async () => {
  const shown = mount();
  await until(() => expect(shown.current.data).toBeDefined());
  answer = () => HttpResponse.json({ detail: "away" }, { status: 503 });
  await pass(5_100);
  await until(() => expect(shown.current.isError).toBe(true));
  const then = asked;
  await pass(12_000);
  expect(asked).toBe(then);
  expect(shown.current.data?.status).toBe("running");
  answer = () => HttpResponse.json(running);
  await pass(4_000);
  await until(() => expect(shown.current.isError).toBe(false));
});

it("asks no more once there is no such Batch", async () => {
  const shown = mount();
  await until(() => expect(shown.current.data).toBeDefined());
  answer = () => HttpResponse.json({ detail: "no Batch b1" }, { status: 404 });
  await pass(5_100);
  await until(() => expect(shown.current.gone).toBe(true));
  const then = asked;
  await pass(120_000);
  expect(asked).toBe(then);
});
