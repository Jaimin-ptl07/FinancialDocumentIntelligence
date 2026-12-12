import { describe, expect, it } from "vitest";

import { fact, history, metricResult } from "@/test/companyFixtures";
import {
  factRupees,
  firstReported,
  latestPoint,
  metricSeries,
  moneyMovement,
  pointsMovement,
  priorPoint,
  seriesOf,
  shownFigure,
} from "./companyFigures";

const crore = { scale: "crore", negatives: "parentheses" } as const;

describe("a fact's figure", () => {
  it("is rescaled to the reader's units when the backend gave it in rupees", () => {
    const f = fact("RFOGRS", "FY2025-26", 255324);
    expect(factRupees(f)).toBe(255324e7);
    expect(shownFigure(f, crore)).toEqual({ figure: "2,55,324", unit: "₹ Cr", negative: false });
    expect(shownFigure(f, { scale: "million", negatives: "parentheses" }).figure).toBe("2,553,240");
    expect(shownFigure(fact("PATR", "FY2025-26", -1204), { scale: "crore", negatives: "minus" })).toEqual({
      figure: "−1,204", unit: "₹ Cr", negative: true,
    });
  });

  it("is shown exactly as printed when it cannot be rescaled", () => {
    // No rupee value (the unit was not recognised).
    const unknown = fact("RFOGRS", "FY2025-26", 250000, { normalised: null });
    expect(factRupees(unknown)).toBeNull();
    expect(shownFigure(unknown, crore)).toEqual({ figure: "2,50,000 ₹ crore", unit: null, negative: false });
    // A per-share amount is rupees, not crores of them: never "0.00 Cr".
    const perShare = fact("EPS", "FY2025-26", 0, {
      value: "134.2", printed: "134.20", normalised: "134.2",
      unit: { label: "₹", currency: "INR", scale: "1", printed: "₹", source: "table" },
    });
    expect(shownFigure(perShare, crore).figure).toBe("134.2 ₹");
    // A ratio has no currency at all.
    const ratio = fact("X", "FY2025-26", 0, {
      value: "1.4", normalised: "1.4", unit: { label: "times", currency: null, scale: "1", printed: "times", source: "table" },
    });
    expect(shownFigure(ratio, crore).figure).toBe("1.4 times");
  });
});

describe("a Concept's series", () => {
  const h = history({
    RFOGRS: { "FY2023-24": null, "FY2024-25": null, "FY2025-26": null },
    RFONET: { "FY2023-24": 225458, "FY2024-25": 240893, "FY2025-26": 255324 },
    PATR: { "FY2022-23": 42303, "FY2023-24": null, "FY2025-26": 48553 },
  });

  it("runs oldest first and keeps a gap as a gap", () => {
    expect(seriesOf(h, "PATR")!.points.map((p) => [p.fiscalYear, p.rupees])).toEqual([
      ["FY2022-23", 42303e7], ["FY2023-24", null], ["FY2024-25", null], ["FY2025-26", 48553e7],
    ]);
    expect(seriesOf(h, "NOPE")).toBeNull();
  });

  it("takes revenue under whichever tag the newest Report prints it", () => {
    expect(firstReported(h, ["RFOGRS", "RFONET"])!.concept).toBe("RFONET");
    expect(firstReported(history({ RFOGRS: { "FY2025-26": null } }), ["RFOGRS", "RFONET"])).toBeNull();
  });

  it("compares only with the Fiscal year immediately before", () => {
    const revenue = seriesOf(h, "RFONET")!;
    const latest = latestPoint(revenue)!;
    expect(latest.fiscalYear).toBe("FY2025-26");
    expect(priorPoint(revenue, latest)!.fiscalYear).toBe("FY2024-25");
    // PAT has no FY2024-25: no year-on-year change is claimed across the gap.
    const pat = seriesOf(h, "PATR")!;
    expect(priorPoint(pat, latestPoint(pat)!)).toBeNull();
  });
});

describe("movements", () => {
  it("gives an amount's change as a percentage and a margin's in percentage points", () => {
    expect(moneyMovement(255324e7, 240893e7)).toEqual({ text: "+6.0%", direction: "up" });
    expect(moneyMovement(90, 100)).toEqual({ text: "−10.0%", direction: "down" });
    expect(moneyMovement(100, null)).toBeNull();
    expect(pointsMovement(19.0, 18.2)).toEqual({ text: "+0.8 pp", direction: "up" });
    expect(pointsMovement(24.1, 25.6)).toEqual({ text: "−1.5 pp", direction: "down" });
    expect(pointsMovement(20, 20.01)).toEqual({ text: "0.0 pp", direction: "flat" });
    expect(pointsMovement(null, 20)).toBeNull();
  });

  it("reads a Metric's value only from a result the backend calculated", () => {
    const series = metricSeries([
      metricResult({ fiscal_year: "FY2025-26", value: "19.02" }),
      metricResult({ fiscal_year: "FY2024-25", status: "missing_input", value: null, reasons: ["no revenue"] }),
    ]);
    expect(series.map((p) => [p.fiscalYear, p.value])).toEqual([["FY2024-25", null], ["FY2025-26", 19.02]]);
  });
});
