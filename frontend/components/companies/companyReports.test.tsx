import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { companyReport, processingIn } from "@/test/fixtures";
import { V1 } from "@/test/render";
import { server } from "@/test/setup";
import { companyReportsQuery } from "./companyReports";

const realTimeout = setTimeout;

describe("how often a Company's Reports are asked for", () => {
  let asked = 0;
  let fails = false;

  beforeEach(() => {
    asked = 0;
    fails = false;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server.use(
      http.get(`${V1}/companies/c1/reports`, () => {
        asked += 1;
        return fails
          ? HttpResponse.json({ detail: "down" }, { status: 503 })
          : HttpResponse.json({ reports: [companyReport({ processing: processingIn("processing") })] });
      }),
    );
  });
  afterEach(() => {
    vi.useRealTimers();
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  });

  const mount = () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return renderHook(() => useQuery(companyReportsQuery("c1")), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
  };
  /** Lets time pass, and then answers arrive. */
  const pass = async (ms: number) => {
    await act(() => vi.advanceTimersByTimeAsync(ms));
    await act(() => new Promise<void>((resolve) => realTimeout(resolve, 60)));
  };

  it("every 5 s while one runs, every 15 s once a request has failed", async () => {
    mount();
    await pass(0);
    expect(asked).toBe(1);
    fails = true;
    await pass(5_000);
    expect(asked).toBe(2);
    await pass(12_000);
    expect(asked).toBe(2);
    fails = false;
    await pass(3_000);
    expect(asked).toBe(3);
  });

  it("every 15 s when the first request failed", async () => {
    fails = true;
    const { result } = mount();
    await pass(0);
    expect(result.current.isError).toBe(true);
    fails = false;
    await pass(15_000);
    expect(result.current.data?.reports).toHaveLength(1);
  });

  it("not at all while the tab is hidden", async () => {
    mount();
    await pass(0);
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    await pass(60_000);
    expect(asked).toBe(1);
  });
});
