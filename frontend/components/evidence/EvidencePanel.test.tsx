import { screen } from "@testing-library/react";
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
    renderWithQuery(<EvidencePanel target={{ evidence_id: "doc-26:fact:consolidated:RFOGRS", label: "Revenue" }} companyId="c1" />);
    const pdf = await screen.findByTestId("pdf");
    expect(pdf).toHaveAttribute("data-url", "http://localhost:8000/documents/doc-26/file");
    expect(await screen.findByText("Revenue from operations 2,67,021")).toBeInTheDocument();
    expect(screen.getByTestId("pdf")).toHaveAttribute("data-page", "84");
    expect(screen.getByTestId("pdf")).toHaveAttribute("data-regions", "1");
    expect(screen.getByRole("link", { name: "Open the Report" })).toHaveAttribute("href", "/companies/c1/reports/doc-26");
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
    expect(screen.getByText(/Choose a reference mark/)).toBeInTheDocument();
  });
});
