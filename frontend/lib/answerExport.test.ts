import { describe, expect, it } from "vitest";

import type { Citation, Claim } from "./api/schema";
import { answerMarkdown, claimsCsv, fileStem, hasFigureClaims } from "./answerExport";

const claim = (over: Partial<Claim> = {}): Claim => ({
  claim_id: "k1",
  text: "Revenue from operations was ₹2,67,021 crore",
  kind: "figure",
  evidence_ids: ["ev1"],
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

const citation = (over: Partial<Citation> = {}): Citation => ({
  evidence_id: "ev1",
  kind: "fact",
  claims: [1],
  doc_id: "doc-26",
  doc_key: "acme-2026.pdf",
  version: 1,
  company_id: "c1",
  fiscal_year: "FY2025-26",
  page: 84,
  section: "Statement of Profit and Loss",
  basis: "consolidated",
  table_index: 3,
  row_label: "Revenue from operations",
  column_header: "FY2025-26",
  chunk_id: null,
  bounding_regions: [],
  ...over,
});

const numbered = [
  { n: 1, claim: claim(), citations: [citation()] },
  {
    n: 2,
    claim: claim({ claim_id: "k2", kind: "qualitative", text: 'Growth was "broad-based", the Report says', value: null, unit: null, concept: null }),
    citations: [citation({ evidence_id: "ev2", page: 12, row_label: null, column_header: null, section: "Management discussion" })],
  },
];

describe("answerMarkdown", () => {
  it("appends the numbered sources, each with where it was found", () => {
    expect(answerMarkdown("Revenue was ₹2,67,021 crore [1]. Growth was broad-based [2].\n", numbered)).toBe(
      [
        "Revenue was ₹2,67,021 crore [1]. Growth was broad-based [2].",
        "",
        "## Sources",
        "",
        "1. Revenue from operations was ₹2,67,021 crore (acme-2026.pdf, FY2025-26, consolidated, page 84, Revenue from operations, FY2025-26)",
        '2. Growth was "broad-based", the Report says (acme-2026.pdf, FY2025-26, consolidated, page 12, Management discussion)',
        "",
      ].join("\n"),
    );
  });

  it("is just the text when nothing was verified", () => {
    expect(answerMarkdown("  FDI could not verify an answer.  ", [])).toBe("FDI could not verify an answer.");
  });
});

describe("claimsCsv", () => {
  it("has one row per verified figure Claim with its source, quoted where needed", () => {
    const csv = claimsCsv(numbered, (id) => (id === "c1" ? "ACME, Limited" : null));
    expect(csv.split("\r\n")).toEqual([
      "Source,Claim,Concept,Company,Fiscal year,Basis,Value,Unit,Report,Page,Row,Column",
      '1,"Revenue from operations was ₹2,67,021 crore",RFOGRS,"ACME, Limited",FY2025-26,consolidated,"2,67,021",crore,acme-2026.pdf,84,Revenue from operations,FY2025-26',
      "",
    ]);
    expect(hasFigureClaims(numbered)).toBe(true);
    expect(hasFigureClaims(numbered.slice(1))).toBe(false);
  });

  it("falls back to the Company id when its name is not known", () => {
    expect(claimsCsv(numbered.slice(0, 1), () => null).split("\r\n")[1]).toContain(",RFOGRS,c1,");
  });
});

describe("fileStem", () => {
  it("makes a file name out of a question", () => {
    expect(fileStem("How has TCS's operating margin moved?")).toBe("how-has-tcs-s-operating-margin-moved");
    expect(fileStem("  ???  ")).toBe("answer");
    expect(fileStem("a".repeat(100)).length).toBe(60);
  });
});
