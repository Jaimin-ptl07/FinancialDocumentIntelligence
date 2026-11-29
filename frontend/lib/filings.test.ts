import { describe, expect, it } from "vitest";

import type { CompanyReport } from "./api/schema";
import { fiscalYearLabel, groupByFiscalYear, guessFiscalYear, isValidCin } from "./filings";

describe("isValidCin", () => {
  it("accepts a 21-character CIN however it is spaced or cased", () => {
    expect(isValidCin("L17110MH1973PLC019786")).toBe(true);
    expect(isValidCin(" l17110mh1973plc019786 ")).toBe(true);
  });
  it("refuses anything else", () => {
    expect(isValidCin("L1234")).toBe(false);
    expect(isValidCin("X17110MH1973PLC019786")).toBe(false);
  });
});

describe("fiscalYearLabel", () => {
  it.each([
    ["FY2024-25", "FY2024-25"],
    ["2024-25", "FY2024-25"],
    ["fy 2024-2025", "FY2024-25"],
    ["FY24-25", "FY2024-25"],
    ["1999-00", "FY1999-00"],
  ])("reads %s as %s", (input, label) => expect(fiscalYearLabel(input)).toBe(label));

  it.each(["2024-26", "last year", "2024", ""])("refuses %j", (input) => expect(fiscalYearLabel(input)).toBeNull());
});

describe("guessFiscalYear", () => {
  it.each([
    ["RIL_AR_2024-25.pdf", "FY2024-25"],
    ["annual-report-2023_2024.pdf", "FY2023-24"],
    ["tcs-fy25.pdf", "FY2024-25"],
    ["Integrated Annual Report 2025.pdf", "FY2024-25"],
  ])("reads %s as %s", (name, label) => expect(guessFiscalYear(name)).toBe(label));

  it("says nothing when the name says nothing", () => {
    expect(guessFiscalYear("annual-report.pdf")).toBeNull();
    expect(guessFiscalYear("2023 and 2025.pdf")).toBeNull();
  });
});

describe("groupByFiscalYear", () => {
  const r = (doc_id: string, fiscal_year: string | null) => ({ doc_id, fiscal_year }) as CompanyReport;

  it("groups newest year first, with Reports of no year yet last", () => {
    const groups = groupByFiscalYear([r("a", null), r("b", "FY2023-24"), r("c", "FY2025-26"), r("d", "FY2023-24")]);
    expect(groups.map((g) => [g.fiscalYear, g.reports.map((x) => x.doc_id)])).toEqual([
      ["FY2025-26", ["c"]],
      ["FY2023-24", ["b", "d"]],
      [null, ["a"]],
    ]);
  });
});
