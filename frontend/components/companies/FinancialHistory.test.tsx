import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { Comparison, Fact, Observation } from "@/lib/api/schema";
import { FactCell } from "./FinancialHistory";
import { ComparisonView } from "./MetricWorkbench";

const unit = { label: "₹ crore", currency: "INR", scale: "10000000", printed: "₹ in crore", source: "table" };

const observation = (over: Partial<Observation>): Observation => ({
  id: "o1", doc_id: "doc-26", doc_key: "acme-2026.pdf", version: 1, report_fiscal_year: "FY2025-26",
  column: "prior", source: "statement", value: "250000", printed: "2,50,000", unit, normalised: null,
  period_kind: "duration", period_end: "2025-03-31", label: "Revenue from operations", page: 84,
  table_index: 3, evidence_id: "ev-26-prior", line_item_evidence_id: null, validation: "passed",
  confidence: null, inputs: [], ...over,
});

const restated: Fact = {
  concept: "RFOGRS", fiscal_year: "FY2024-25", basis: "consolidated", status: "reported",
  value: "250000", printed: "2,50,000", unit, normalised: null, period_kind: "duration",
  period_end: "2025-03-31", validation: "passed", restated: true,
  restatement: { original: observation({ id: "o0", doc_id: "doc-25", report_fiscal_year: "FY2024-25", value: "248000", printed: "2,48,000", page: 90, evidence_id: "ev-25" }), difference: "2000" },
  sources_differ: null, derived: null, evidence_ids: ["ev-26-prior"], selected: observation({}),
  observations: [], checks: [],
};

describe("FactCell", () => {
  it("marks a restated figure and keeps the original value one click away", async () => {
    const open = vi.fn();
    render(<FactCell fact={restated} label="Revenue, FY2024-25" active={false} onOpen={open} />);
    expect(screen.getByText("2,50,000 ₹ crore")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Revenue, FY2024-25 was restated; show the original" }));
    expect(screen.getByText(/First printed 2,48,000 ₹ crore in the FY2024-25 Report/)).toHaveTextContent("difference 2000");
    await userEvent.click(screen.getByRole("button", { name: "Show the original Revenue, FY2024-25 on its page" }));
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ evidence_id: "ev-25", doc_id: "doc-25", page: 90 }));
  });

  it("opens the figure on its own page", async () => {
    const open = vi.fn();
    render(<FactCell fact={restated} label="Revenue, FY2024-25" active={false} onOpen={open} />);
    await userEvent.click(screen.getByRole("button", { name: "Show Revenue, FY2024-25 on its page" }));
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ evidence_id: "ev-26-prior", doc_id: "doc-26", page: 84 }));
  });
});

describe("ComparisonView", () => {
  it("shows why FDI will not compare, with each result's formula and inputs", () => {
    const comparison: Comparison = {
      results: [
        {
          metric: "operating_margin", company_id: "c1", fiscal_year: "FY2025-26", basis: "consolidated",
          status: "not_comparable", value: null, unit: "percent", formula: "EBIT / revenue × 100",
          inputs: [{ name: "revenue", concept: "RFOGRS", fiscal_year: "FY2025-26", value: "267021", unit: "crore", normalised: null, status: "reported", evidence_ids: ["ev-1"] }],
          reasons: ["only a standalone figure exists for FY2025-26"], warnings: [], normalised: null, period_end: null,
        },
      ],
      comparisons: [{ comparable: false, reasons: ["mixed bases: consolidated and standalone"], warnings: [] }],
    };
    render(<ComparisonView comparison={comparison} onOpenEvidence={() => {}} />);
    expect(screen.getByRole("note")).toHaveTextContent("Not comparable");
    expect(screen.getByRole("note")).toHaveTextContent("mixed bases: consolidated and standalone");
    expect(screen.getByText("EBIT / revenue × 100")).toBeInTheDocument();
    expect(screen.getByText("Why not: only a standalone figure exists for FY2025-26")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show revenue FY2025-26 on its page" })).toBeInTheDocument();
  });
});
