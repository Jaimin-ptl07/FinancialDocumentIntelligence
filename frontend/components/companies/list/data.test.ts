import { describe, expect, it } from "vitest";

import type { Fact, History } from "@/lib/api/schema";
import { companyReport, processingIn } from "@/test/fixtures";
import { extractionOf, limiter, listingsOf } from "./data";
import { headlineFigures, headlineText, rupeesOf } from "./figures";

describe("extractionOf", () => {
  it("is not started with no filings", () => {
    expect(extractionOf([])).toMatchObject({ state: "not_started", total: 0 });
  });

  it("is extracted only when every filing is ready", () => {
    expect(extractionOf([companyReport(), companyReport({ doc_id: "b" })])).toMatchObject({
      state: "extracted",
      ready: 2,
      detail: "2 of 2 filings extracted",
    });
  });

  it("is in progress while any filing is still being read", () => {
    expect(extractionOf([companyReport(), companyReport({ doc_id: "b", processing: processingIn("processing") })])).toMatchObject({
      state: "in_progress",
      reading: 1,
      detail: "1 of 2 filings extracted, 1 in progress",
    });
  });

  it("is failed when any filing failed, even beside one in progress", () => {
    const e = extractionOf([
      companyReport({ processing: processingIn("processing") }),
      companyReport({ doc_id: "b", processing: processingIn("stopped") }),
    ]);
    expect(e).toMatchObject({ state: "failed", failed: 1, reading: 1 });
    expect(e.detail).toBe("0 of 2 filings extracted, 1 in progress, 1 failed");
  });
});

describe("extractionOf, for a filing that is in use", () => {
  it("stays extracted while it is updated, after that failed, and with gaps, which it counts", () => {
    const e = extractionOf([
      companyReport({ processing: processingIn("updating") }),
      companyReport({ processing: processingIn("update_failed") }),
      companyReport({ processing: processingIn("with_gaps") }),
    ]);
    expect(e.state).toBe("extracted");
    expect(e.detail).toBe("3 of 3 filings extracted, 2 with gaps");
  });

  it("does not call a filing nobody has started in progress", () => {
    const idle = companyReport({ processing: processingIn("waiting", { step: null, ahead: null }) });
    expect(extractionOf([idle])).toMatchObject({ state: "not_started", reading: 0 });
  });
});

describe("listingsOf", () => {
  it("keeps exchange codes, NSE first, and leaves aliases out", () => {
    expect(
      listingsOf([
        { id: "1", type: "alias", value: "TCS Ltd" },
        { id: "2", type: "isin", value: "INE467B01029" },
        { id: "3", type: "bse_code", value: "532540" },
        { id: "4", type: "nse_symbol", value: "TCS" },
      ]),
    ).toEqual([
      { label: "NSE", value: "TCS" },
      { label: "BSE", value: "532540" },
      { label: "ISIN", value: "INE467B01029" },
    ]);
  });
});

describe("limiter", () => {
  it("runs no more than its limit at once, and everything in the end", async () => {
    const run = limiter(2);
    let active = 0;
    let peak = 0;
    const call = (n: number) => async () => {
      active += 1;
      peak = Math.max(peak, active);
      await new Promise((r) => setTimeout(r, 5));
      active -= 1;
      return n;
    };
    const results = await Promise.all([1, 2, 3, 4, 5].map((n) => run(call(n))));
    expect(results).toEqual([1, 2, 3, 4, 5]);
    expect(peak).toBe(2);
  });

  it("keeps going after a call fails", async () => {
    const run = limiter(1);
    const failed = run(() => Promise.reject(new Error("no")));
    const next = run(() => Promise.resolve("yes"));
    await expect(failed).rejects.toThrow("no");
    await expect(next).resolves.toBe("yes");
  });
});

const unit = { label: "₹ crore", currency: "INR", scale: "10000000", printed: "₹ in crore", source: "table" };
const fact = (over: Partial<Fact>): Fact => ({ value: "100", printed: "100", unit, normalised: null, ...over }) as Fact;
const cell = (fiscal_year: string, f: Fact | null) => ({ fiscal_year, fact: f, gap: null });

describe("headline figures", () => {
  it("takes each figure from the newest year that reports it, preferring gross revenue", () => {
    const history = {
      company_id: "c",
      basis: "consolidated",
      fiscal_years: [],
      rows: [
        { concept: "RFONET", cells: [cell("FY2025-26", fact({ value: "90" }))] },
        { concept: "RFOGRS", cells: [cell("FY2024-25", fact({ value: "80" })), cell("FY2025-26", fact({ value: "95" }))] },
        { concept: "PATR", cells: [cell("FY2024-25", fact({ value: "12" })), cell("FY2025-26", null)] },
      ],
    } as History;
    expect(headlineFigures(history).map((h) => [h.concept, h.fiscalYear, h.fact.value])).toEqual([
      ["RFOGRS", "FY2025-26", "95"],
      ["PATR", "FY2024-25", "12"],
    ]);
    expect(headlineFigures(undefined)).toEqual([]);
  });

  it("reads rupees from the normalised amount, else from value and scale", () => {
    expect(rupeesOf(fact({ value: "255324" }))).toBe(255324e7);
    expect(rupeesOf(fact({ value: "1", normalised: "5000000" }))).toBe(5_000_000);
    expect(rupeesOf(fact({ unit: { ...unit, currency: null } }))).toBeNull();
    expect(rupeesOf(fact({ value: null }))).toBeNull();
  });

  it("prints money at the reader's scale and anything else as printed", () => {
    expect(headlineText(fact({ value: "255324" }), { scale: "crore" })).toBe("₹2,55,324 Cr");
    expect(headlineText(fact({ value: "255324" }), { scale: "million" })).toBe("₹2,553,240 Mn");
    expect(headlineText(fact({ value: "18.4", unit: { ...unit, label: "%", currency: null } }), {})).toBe("18.4 %");
  });
});
