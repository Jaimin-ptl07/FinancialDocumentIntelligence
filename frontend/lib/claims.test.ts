import { describe, expect, it } from "vitest";

import { presentStatus, segmentAnswer } from "./claims";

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

describe("presentStatus", () => {
  it("carries each status by the ledger's marks, never a hue", () => {
    expect(presentStatus("verified")).toMatchObject({ mark: "tick", glyph: "✓" });
    expect(presentStatus("contradicted").mark).toBe("struck");
    expect(presentStatus("unsupported")).toMatchObject({ mark: "flag", label: "Not verified" });
    expect(presentStatus("pending").label).toBe("Inconclusive");
    expect(presentStatus("anything-new").mark).toBe("flag");
  });
});
