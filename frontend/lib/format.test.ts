import { describe, expect, it } from "vitest";
import {
  formatAmount,
  formatBytes,
  formatConfidence,
  formatPercent,
  inkOpacity,
} from "./format";

describe("formatAmount", () => {
  it("groups an integer in the Indian numbering system", () => {
    expect(formatAmount(124850)).toBe("1,24,850.00");
  });

  it("renders a null value as an em dash", () => {
    expect(formatAmount(null)).toBe("—");
  });

  it("passes a non-numeric value through unchanged", () => {
    expect(formatAmount("Reliance Industries Limited")).toBe(
      "Reliance Industries Limited",
    );
  });
});

describe("inkOpacity", () => {
  it("renders a fully confident value at full ink", () => {
    expect(inkOpacity(1)).toBe(1);
  });

  it("renders a zero-confidence value at the floor, still legible", () => {
    expect(inkOpacity(0)).toBe(0.45);
  });

  it("clamps a confidence outside 0..1", () => {
    expect(inkOpacity(-3)).toBe(0.45);
    expect(inkOpacity(9)).toBe(1);
  });
});

describe("formatConfidence", () => {
  it("renders two decimal places", () => {
    expect(formatConfidence(0.9234)).toBe("0.92");
  });
});

describe("formatBytes", () => {
  it("reports a multi-megabyte filing in MB", () => {
    expect(formatBytes(4_200_000)).toBe("4.0 MB");
  });

  it("reports a missing size as an em dash", () => {
    expect(formatBytes(null)).toBe("—");
  });
});

describe("formatPercent", () => {
  it("rounds to a whole percent", () => {
    expect(formatPercent(0.876)).toBe("88%");
  });
});

import { formatChange, formatFiscalYear, formatMoney, formatRelative, moneyParts } from "./format";

describe("formatMoney", () => {
  it("prints rupees in crore with Indian grouping and the unit", () => {
    expect(formatMoney(2553240000000)).toBe("₹2,55,324 Cr");
    expect(formatMoney(48500000)).toBe("₹4.85 Cr");
  });

  it("rescales to lakh or million; million groups the Western way", () => {
    expect(formatMoney(2553240000000, { scale: "lakh" })).toBe("₹2,55,32,400 L");
    expect(formatMoney(2553240000000, { scale: "million" })).toBe("₹2,553,240 Mn");
  });

  it("shows a negative in parentheses, or with a true minus sign", () => {
    expect(formatMoney(-12040000000)).toBe("(₹1,204 Cr)");
    expect(formatMoney(-12040000000, { negatives: "minus" })).toBe("−₹1,204 Cr");
    expect(moneyParts(-12040000000)).toMatchObject({ figure: "(1,204)", unit: "₹ Cr", negative: true });
  });

  it("does not call a rounded-away amount negative", () => {
    expect(formatMoney(-10)).toBe("₹0 Cr");
    expect(moneyParts(-10)?.negative).toBe(false);
  });

  it("prints a dash for a missing amount", () => {
    expect(formatMoney(null)).toBe("—");
    expect(formatMoney(Number.NaN)).toBe("—");
  });
});

describe("formatChange", () => {
  it("signs the change against the prior amount", () => {
    expect(formatChange(255324, 240893)).toBe("+6.0%");
    expect(formatChange(90, 100)).toBe("−10.0%");
    expect(formatChange(100, 100)).toBe("0.0%");
    // From a loss to a smaller loss is an improvement.
    expect(formatChange(-50, -100)).toBe("+50.0%");
  });

  it("has nothing to say without a base", () => {
    expect(formatChange(100, 0)).toBeNull();
    expect(formatChange(100, null)).toBeNull();
  });
});

describe("formatFiscalYear", () => {
  it("spells every form the same way", () => {
    for (const form of ["2025-26", "FY2025-26", "FY 2025-2026", "2025/26", "FY26", "FY2026"]) {
      expect(formatFiscalYear(form)).toBe("FY2025-26");
    }
  });

  it("leaves what it does not recognise alone", () => {
    expect(formatFiscalYear("2025")).toBe("2025");
    expect(formatFiscalYear("Q2 FY26")).toBe("Q2 FY26");
    expect(formatFiscalYear(null)).toBe("—");
  });
});

describe("formatRelative", () => {
  const now = new Date("2026-12-12T12:00:00Z");
  it("reads as a person would say it", () => {
    expect(formatRelative("2026-12-12T11:59:40Z", now)).toBe("just now");
    expect(formatRelative("2026-12-12T09:00:00Z", now)).toBe("3 hours ago");
    expect(formatRelative("2026-12-11T10:00:00Z", now)).toBe("yesterday");
    expect(formatRelative("2026-10-01T10:00:00Z", now)).toBe("2 months ago");
    expect(formatRelative(null, now)).toBe("—");
  });
});
