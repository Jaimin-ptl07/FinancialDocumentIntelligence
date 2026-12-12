import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { EvidencePanel } from "./EvidencePanel";

// The canvas is pdf.js; what matters here is WHICH page and regions it is
// asked to draw.
vi.mock("@/components/viewer/PdfCanvas", () => ({
  PdfCanvas: ({ url, page, regions }: { url: string; page: number; regions: { current: unknown[] } }) => (
    <div data-testid="pdf" data-url={url} data-page={page} data-regions={regions.current.length} />
  ),
}));

describe("EvidencePanel", () => {
  it("inspects an Evidence id and draws its page with the region tethered", async () => {
    server.use(
      http.get(`${V1}/evidence/:id`, ({ params }) =>
        HttpResponse.json({
          evidence: {
            evidence_id: params.id, kind: "fact", doc_id: "doc-26", doc_key: "acme-2026.pdf", version: 1,
            company_id: "c1", fiscal_year: "FY2025-26", page: 84, section: "Statement of Profit and Loss",
            section_type: null, basis: "consolidated", content: "Revenue from operations 2,67,021",
            table_index: 3, cell_refs: [], links: [], value: 267021, retrieval_path: null, retrieval_paths: [], score: null,
            bounding_regions: [{ pageNumber: 84, polygon: [1, 1, 2, 1, 2, 1.2, 1, 1.2] }],
          },
          context: {},
        }),
      ),
    );
    const { client } = renderWithQuery(
      <EvidencePanel
        target={{
          evidence_id: "doc-26:fact:consolidated:RFOGRS", label: "Revenue", value: "2,67,021",
          row_label: "Revenue from operations", column_header: "FY2025-26",
        }}
        companyId="c1"
      />,
    );
    // The Company's name comes from what the screen already loaded.
    client.setQueryData(["company", "c1"], { id: "c1", cin: "L1", name: "ACME Limited" });
    const pdf = await screen.findByTestId("pdf");
    expect(pdf).toHaveAttribute("data-url", "http://localhost:8000/documents/doc-26/file");
    // The passage, with the cited value marked in it.
    const quote = (await screen.findByText("2,67,021")).closest("blockquote");
    expect(quote).toHaveTextContent("Revenue from operations 2,67,021");
    expect(screen.getByText("2,67,021").tagName).toBe("MARK");
    expect(screen.getByTestId("pdf")).toHaveAttribute("data-page", "84");
    expect(screen.getByTestId("pdf")).toHaveAttribute("data-regions", "1");
    // Company, Report, Fiscal year, page and table cell.
    const facts = screen.getByRole("region", { name: "Evidence" });
    for (const fact of ["ACME Limited", "acme-2026.pdf", "FY2025-26, consolidated", "Revenue from operations, FY2025-26 (table 3)"]) {
      expect(within(facts).getByText(fact)).toBeInTheDocument();
    }
    expect(screen.getByRole("link", { name: "Open report" })).toHaveAttribute("href", "/companies/c1/reports/doc-26?page=84");
  });

  it("draws a known page straight away and can page away and back", async () => {
    renderWithQuery(<EvidencePanel target={{ evidence_id: null, doc_id: "doc-9", page: 12, label: "Cash" }} />);
    expect(screen.getByTestId("pdf")).toHaveAttribute("data-page", "12");
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByTestId("pdf")).toHaveAttribute("data-page", "13");
    await userEvent.click(screen.getByRole("button", { name: "Back to p12" }));
    expect(screen.getByTestId("pdf")).toHaveAttribute("data-page", "12");
  });

  it("invites a choice when nothing is selected", () => {
    renderWithQuery(<EvidencePanel target={null} />);
    expect(screen.getByText("No source selected")).toBeInTheDocument();
    expect(screen.getByText(/Select a citation/)).toBeInTheDocument();
  });

  it("says why a source could not be inspected, and tries again", async () => {
    let calls = 0;
    server.use(
      http.get(`${V1}/evidence/:id`, () => {
        calls += 1;
        return HttpResponse.json({ detail: "Evidence ev9 is no longer held." }, { status: 404 });
      }),
    );
    renderWithQuery(<EvidencePanel target={{ evidence_id: "ev9", doc_id: "doc-9", page: 3 }} onClose={() => {}} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("This source could not be inspected");
    expect(alert).toHaveTextContent("no longer held");
    // What the caller knew is still drawn.
    expect(screen.getByTestId("pdf")).toHaveAttribute("data-page", "3");
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(calls).toBe(2));
    expect(screen.getByRole("button", { name: "Close the Evidence" })).toBeInTheDocument();
  });
});
