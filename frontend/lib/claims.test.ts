import { describe, expect, it } from "vitest";

import { figureBefore, presentStatus, segmentAnswer } from "./claims";

describe("segmentAnswer", () => {
  const known = new Set([1, 2, 3]);

  it("turns [n] into reference marks for the cited Claims", () => {
    expect(segmentAnswer("Revenue rose to ₹2,67,021 crore [1], margin fell [2, 3].", known)).toEqual([
      { text: "Revenue rose to ₹2,67,021 crore " },
      { mark: 1 },
      { text: ", margin fell " },
      { mark: 2 },
      { mark: 3 },
      { text: "." },
    ]);
  });

  it("leaves a bracketed number that cites nothing as text", () => {
    expect(segmentAnswer("Note [24] explains it [1]", known)).toEqual([
      { text: "Note [24] explains it " },
      { mark: 1 },
    ]);
  });
});

describe("a mark with its figure", () => {
  const known = new Set([1, 2]);
  const claims = new Map([
    [1, { kind: "figure", value: "2,67,021" }],
    [2, { kind: "qualitative", value: null }],
  ]);

  it("lifts the Claim's printed figure into the mark that follows it", () => {
    expect(segmentAnswer("Revenue rose to ₹2,67,021 crore [1], broadly [2].", known, claims)).toEqual([
      { text: "Revenue rose to " },
      { mark: 1, figure: "₹2,67,021 crore" },
      { text: ", broadly " },
      { mark: 2 },
      { text: "." },
    ]);
  });

  it("matches the value however it is grouped, with a unit or a percent sign", () => {
    expect(figureBefore("Revenue was Rs. 267021 Cr", { kind: "figure", value: "2,67,021" })).toEqual({
      start: 12,
      figure: "Rs. 267021 Cr",
    });
    expect(figureBefore("Margin was 24.6%  ", { kind: "figure", value: "24.6" })).toEqual({ start: 11, figure: "24.6%" });
    expect(figureBefore("A loss of (1,200) crore", { kind: "figure", value: "1,200" })?.figure).toBe("(1,200) crore");
  });

  it("never glues a mark to a number the Claim does not carry", () => {
    // The year, not the Claim's value, is what precedes the mark.
    expect(figureBefore("Revenue grew 12% in FY2026", { kind: "figure", value: "12" })).toBeNull();
    expect(figureBefore("Revenue was ₹2,60,000 crore", { kind: "figure", value: "2,67,021" })).toBeNull();
    expect(figureBefore("Revenue was ₹2,67,021 crore", { kind: "qualitative", value: null })).toBeNull();
    expect(figureBefore("Revenue was ₹2,67,021 crore", undefined)).toBeNull();
    // Inside emphasis the span cannot be lifted out.
    expect(figureBefore("Revenue was **₹2,67,021 crore", { kind: "figure", value: "2,67,021" })).toBeNull();
    // Only the first of several marks takes the figure.
    expect(segmentAnswer("₹2,67,021 crore [1, 2]", known, claims)).toEqual([
      { mark: 1, figure: "₹2,67,021 crore" },
      { mark: 2 },
    ]);
  });
});

describe("presentStatus", () => {
  it("carries each status by the ledger's marks, never a hue", () => {
    expect(presentStatus("verified")).toMatchObject({ mark: "tick", glyph: "✓" });
    expect(presentStatus("contradicted").mark).toBe("struck");
    expect(presentStatus("unsupported")).toMatchObject({ mark: "flag", label: "Not verified" });
    expect(presentStatus("pending").label).toBe("Inconclusive");
    expect(presentStatus("anything-new").mark).toBe("flag");
  });
});
