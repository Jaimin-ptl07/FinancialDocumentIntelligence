import { describe, expect, it } from "vitest";

import type { Claim } from "./api/schema";
import { cellKey, comparisonTables } from "./comparison";

const claim = (over: Partial<Claim>): Claim => ({
  claim_id: "k",
  text: "",
  kind: "figure",
  evidence_ids: [],
  company_id: "c1",
  concept: "RFOGRS",
  metric: null,
  fiscal_year: "FY2025-26",
  basis: "consolidated",
  value: "2,67,021",
  unit: "crore",
  status: "verified",
  checks: [],
  reason: null,
  task_id: null,
  ...over,
});

const numbered = (claims: Claim[]) => claims.map((c, i) => ({ n: i + 1, claim: c }));

describe("comparisonTables", () => {
  it("compares one concept across Companies", () => {
    const [table, ...rest] = comparisonTables(numbered([claim({}), claim({ company_id: "c2", value: "1,10,000" })]));
    expect(rest).toEqual([]);
    expect(table).toMatchObject({
      concept: "RFOGRS",
      label: "Revenue from operations",
      unit: "crore",
      basis: "consolidated",
      companies: ["c1", "c2"],
      fiscalYears: ["FY2025-26"],
    });
    expect(table.cells[cellKey("c2", "FY2025-26")]).toEqual({ n: 2, value: "1,10,000", amount: 110000 });
  });

  it("compares one concept across Fiscal years, however the year is spelled, oldest first", () => {
    const [table] = comparisonTables(
      numbered([claim({ fiscal_year: "2025-26" }), claim({ fiscal_year: "FY2024-25", value: "(1,200.5)" })]),
    );
    expect(table.fiscalYears).toEqual(["FY2024-25", "FY2025-26"]);
    expect(table.cells[cellKey("c1", "FY2024-25")].amount).toBe(-1200.5);
  });

  it("makes no table from a single figure, or from figures that are not comparable", () => {
    expect(comparisonTables(numbered([claim({})]))).toEqual([]);
    // Different concepts, units or bases are different things.
    expect(comparisonTables(numbered([claim({}), claim({ company_id: "c2", concept: "PATR" })]))).toEqual([]);
    expect(comparisonTables(numbered([claim({}), claim({ company_id: "c2", unit: "lakh" })]))).toEqual([]);
    expect(comparisonTables(numbered([claim({}), claim({ company_id: "c2", basis: "standalone" })]))).toEqual([]);
  });

  it("never guesses: a Claim without a Company, year, concept or value is left out", () => {
    for (const missing of [{ company_id: null }, { fiscal_year: null }, { concept: null }, { value: null }]) {
      expect(comparisonTables(numbered([claim({}), claim({ company_id: "c2", ...missing })]))).toEqual([]);
    }
    expect(comparisonTables(numbered([claim({}), claim({ company_id: "c2", kind: "qualitative" })]))).toEqual([]);
    expect(comparisonTables(numbered([claim({}), claim({ company_id: "c2", status: "unsupported" })]))).toEqual([]);
  });

  it("makes no table when two Claims disagree about one cell", () => {
    expect(
      comparisonTables(numbered([claim({}), claim({ value: "2,60,000" }), claim({ company_id: "c2", value: "1,10,000" })])),
    ).toEqual([]);
  });

  it("carries the concept code when FDI has no readable name for it", () => {
    const [table] = comparisonTables(numbered([claim({ concept: "XYZ" }), claim({ concept: "XYZ", company_id: "c2" })]));
    expect(table.label).toBeNull();
    expect(table.concept).toBe("XYZ");
  });
});
