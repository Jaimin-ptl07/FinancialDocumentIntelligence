import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Comparison, Fact } from "@/lib/api/schema";
import { setNumberPreferences } from "@/lib/preferences";
import { fact, history, observation } from "@/test/companyFixtures";
import { V1, renderWithQuery } from "@/test/render";
import { server, setSearchParams } from "@/test/setup";
import { FactCell, FinancialHistory } from "./FinancialHistory";
import { ComparisonView } from "./MetricWorkbench";

// The Evidence panel draws a PDF page; what it is asked to show is the point here.
vi.mock("@/components/evidence/EvidencePanel", () => ({
  EvidencePanel: ({ target }: { target: { evidence_id: string | null; label?: string | null } | null }) => (
    <p data-testid="evidence">{target ? `${target.label} from ${target.evidence_id}` : "nothing"}</p>
  ),
}));

const CRORE = 10_000_000;

const restated: Fact = fact("RFOGRS", "FY2024-25", 250000, {
  restated: true,
  restatement: {
    original: observation({
      id: "o0", doc_id: "doc-25", report_fiscal_year: "FY2024-25", value: "248000", printed: "2,48,000",
      normalised: String(248000 * CRORE), page: 90, evidence_id: "ev-25",
    }),
    difference: String(2000 * CRORE),
  },
  evidence_ids: ["ev-26-prior"],
  selected: observation({ evidence_id: "ev-26-prior", doc_id: "doc-26", page: 84 }),
});

beforeEach(() => setNumberPreferences({ scale: "crore", negatives: "parentheses" }));

describe("FactCell", () => {
  it("marks a restated figure and keeps the original value one click away", async () => {
    const open = vi.fn();
    render(<FactCell fact={restated} label="Revenue, FY2024-25" active={false} onOpen={open} />);
    expect(screen.getByText("2,50,000")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Revenue, FY2024-25 was restated; show the original" }));
    expect(screen.getByText(/First printed ₹2,48,000 Cr in the FY2024-25 Report/)).toHaveTextContent(
      "difference ₹2,000 Cr",
    );
    await userEvent.click(screen.getByRole("button", { name: "Show the original Revenue, FY2024-25 on its page" }));
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ evidence_id: "ev-25", doc_id: "doc-25", page: 90 }));
  });

  it("makes the figure itself the way to its page", async () => {
    const open = vi.fn();
    render(<FactCell fact={restated} label="Revenue, FY2024-25" active={false} onOpen={open} />);
    await userEvent.click(screen.getByRole("button", { name: "2,50,000 . Show Revenue, FY2024-25 on its page" }));
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ evidence_id: "ev-26-prior", doc_id: "doc-26", page: 84 }));
  });

  it("prints the figure in the units asked for, and as printed when it has no rupee value", () => {
    const { rerender } = render(
      <FactCell fact={restated} label="Revenue" active={false} onOpen={() => {}} numbers={{ scale: "lakh", negatives: "parentheses" }} />,
    );
    expect(screen.getByText("2,50,00,000")).toBeInTheDocument();
    rerender(<FactCell fact={{ ...restated, normalised: null }} label="Revenue" active={false} onOpen={() => {}} />);
    expect(screen.getByText("2,50,000 ₹ crore")).toBeInTheDocument();
  });

  it("is plain text when nothing says where the figure came from", () => {
    const orphan = { ...fact("PATR", "FY2025-26", 48553), evidence_ids: [], selected: observation({ evidence_id: null, doc_id: "", page: null }) };
    render(<FactCell fact={orphan} label="Profit after tax" active={false} onOpen={() => {}} />);
    expect(screen.getByText("48,553")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("FinancialHistory", () => {
  const asked: URL[] = [];
  beforeEach(() => {
    asked.length = 0;
    server.use(
      http.get(`${V1}/analytics/metrics`, () => HttpResponse.json([])),
      http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: [] })),
      http.get(`${V1}/companies/c1/financial-history`, ({ request }) => {
        const url = new URL(request.url);
        asked.push(url);
        const concepts = url.searchParams.getAll("concepts");
        const all: Record<string, Record<string, number | null>> = {
          RFOGRS: { "FY2024-25": 240893, "FY2025-26": 255324 },
          PATR: { "FY2024-25": null, "FY2025-26": 48553 },
          TOTFC: { "FY2024-25": 778, "FY2025-26": 796 },
        };
        const basis = url.searchParams.get("basis") as "consolidated" | "standalone";
        return HttpResponse.json(
          history(Object.fromEntries(concepts.filter((c) => all[c]).map((c) => [c, all[c]])), basis),
        );
      }),
    );
  });

  it("lays the statement out with the newest Fiscal year first and says what is not reported", async () => {
    renderWithQuery(<FinancialHistory companyId="c1" />);
    const table = await screen.findByRole("table", { name: /Financial history, consolidated, in ₹ Cr/ });
    expect(within(table).getAllByRole("columnheader").slice(1, 3).map((h) => h.textContent)).toEqual(["FY2025-26", "FY2024-25"]);
    const pat = within(table).getByRole("rowheader", { name: /Profit after tax/ }).closest("tr")!;
    expect(pat).toHaveTextContent("48,553");
    expect(within(pat).getByText("not reported in any Report read")).toBeInTheDocument();
  });

  it("opens a figure's Evidence in a side sheet", async () => {
    renderWithQuery(<FinancialHistory companyId="c1" />);
    await userEvent.click(
      await screen.findByRole("button", { name: /Show Revenue from operations, FY2025-26 on its page/ }),
    );
    const sheet = screen.getByRole("dialog", { name: "Evidence" });
    expect(within(sheet).getByTestId("evidence")).toHaveTextContent(
      "Revenue from operations, FY2025-26 from ev-RFOGRS-FY2025-26",
    );
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Evidence" })).toBeNull();
  });

  it("switches units for every figure and remembers the choice", async () => {
    renderWithQuery(<FinancialHistory companyId="c1" />);
    await screen.findByText("2,55,324");
    await userEvent.click(within(screen.getByRole("group", { name: "Units" })).getByRole("button", { name: "Million" }));
    expect(screen.getByText("2,553,240")).toBeInTheDocument();
    expect(screen.getByRole("table", { name: /in ₹ Mn/ })).toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem("fdi-numbers")!).scale).toBe("million");
  });

  it("asks for the other basis when it is chosen", async () => {
    renderWithQuery(<FinancialHistory companyId="c1" />);
    await screen.findByText("2,55,324");
    await userEvent.click(within(screen.getByRole("group", { name: "Basis" })).getByRole("button", { name: "Standalone" }));
    await waitFor(() => expect(asked.at(-1)?.searchParams.get("basis")).toBe("standalone"));
    expect(await screen.findByRole("table", { name: /standalone/ })).toBeInTheDocument();
  });

  it("selects the Concept a link asks for, adding it to the table if it is not there", async () => {
    setSearchParams("concept=totfc");
    renderWithQuery(<FinancialHistory companyId="c1" />);
    const row = (await screen.findByRole("rowheader", { name: /TOTFC/ })).closest("tr")!;
    expect(row).toHaveAttribute("aria-current", "true");
    expect(row).toHaveTextContent("796");
    expect(asked[0].searchParams.getAll("concepts")).toContain("TOTFC");
  });

  it("adds and removes Concepts", async () => {
    server.use(
      http.get(`${V1}/analytics/metrics`, () =>
        HttpResponse.json([
          { name: "interest_cover", label: "Interest cover", formula: "x", description: "", unit: "ratio",
            inputs: [{ name: "finance_costs", concepts: ["TOTFC"] }] },
        ]),
      ),
    );
    renderWithQuery(<FinancialHistory companyId="c1" />);
    await screen.findByText("2,55,324");
    await userEvent.selectOptions(screen.getByLabelText("Add a concept"), "TOTFC");
    expect(await screen.findByRole("rowheader", { name: /Finance costs/ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Remove Finance costs" }));
    await waitFor(() => expect(screen.queryByRole("rowheader", { name: /Finance costs/ })).toBeNull());
  });

  it("says what failed and retries", async () => {
    let calls = 0;
    server.use(
      http.get(`${V1}/companies/c1/financial-history`, () => {
        calls += 1;
        return calls === 1
          ? HttpResponse.json({ detail: "facts are being rebuilt" }, { status: 503 })
          : HttpResponse.json(history({ RFOGRS: { "FY2025-26": 255324 } }));
      }),
    );
    renderWithQuery(<FinancialHistory companyId="c1" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The financial history did not load");
    expect(alert).toHaveTextContent("facts are being rebuilt");
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("2,55,324")).toBeInTheDocument();
  });

  it("points to the Reports tab when the Company has no figures at all", async () => {
    server.use(http.get(`${V1}/companies/c1/financial-history`, () => HttpResponse.json(history({}))));
    renderWithQuery(<FinancialHistory companyId="c1" />);
    expect(await screen.findByText("No figures yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to reports" })).toHaveAttribute("href", "/companies/c1/reports");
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
    expect(screen.getByText("Not calculated")).toBeInTheDocument();
    expect(screen.getByText("2,67,021 crore")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show revenue FY2025-26 on its page" })).toBeInTheDocument();
  });
});
