import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { Citation, Claim, NotVerified } from "@/lib/api/schema";
import { AnswerView } from "./AnswerView";

const claim = (id: string, text: string, status: Claim["status"], over: Partial<Claim> = {}): Claim => ({
  claim_id: id,
  text,
  kind: "figure",
  evidence_ids: [`ev-${id}`],
  company_id: "c1",
  concept: "RFOGRS",
  metric: null,
  fiscal_year: "FY2025-26",
  basis: "consolidated",
  value: "2,67,021",
  unit: "crore",
  status,
  checks: [
    { check: "evidence_exists", passed: true, detail: "" },
    { check: "value", passed: status === "verified", detail: status === "verified" ? "" : "Evidence says 2,60,000" },
  ],
  reason: status === "verified" ? null : "value differs",
  task_id: null,
  ...over,
});

const citation: Citation = {
  evidence_id: "ev-k1",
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
  bounding_regions: [{ page_number: 84, polygon: [1, 1, 2, 1, 2, 1.2, 1, 1.2] }],
};

const claims = [
  claim("k1", "Revenue from operations was ₹2,67,021 crore", "verified"),
  claim("k2", "Other income was ₹9,999 crore", "contradicted"),
];
const notVerified: NotVerified[] = [
  { claim_id: "k2", text: "Other income was ₹9,999 crore", status: "contradicted", reason: "the Evidence says ₹4,402 crore" },
];

describe("AnswerView", () => {
  it("puts a reference mark on the cited figure that opens its Evidence on the PDF", async () => {
    const open = vi.fn();
    render(
      <AnswerView text="Revenue was ₹2,67,021 crore [1]." claims={claims} citations={[citation]}
        notVerified={notVerified} onOpenEvidence={open} />,
    );
    // The figure and its source are one chip, named by both.
    const chip = screen.getByRole("button", { name: "₹2,67,021 crore, verified, source 1" });
    expect(chip).toHaveTextContent("₹2,67,021 crore1");
    await userEvent.click(chip);
    expect(open).toHaveBeenCalledWith(
      expect.objectContaining({
        evidence_id: "ev-k1", doc_id: "doc-26", page: 84, regions: citation.bounding_regions,
        value: "2,67,021", row_label: "Revenue from operations", column_header: "FY2025-26", table_index: 3,
      }),
    );
  });

  it("keeps a mark that does not follow its Claim's figure as a bare numbered chip", async () => {
    const open = vi.fn();
    render(
      <AnswerView text="Revenue grew 12% in FY2026 [1]." claims={claims} citations={[citation]}
        notVerified={[]} onOpenEvidence={open} />,
    );
    const chip = screen.getByRole("button", { name: "Verified, source 1" });
    expect(chip).toHaveTextContent(/^1$/);
    await userEvent.click(chip);
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ evidence_id: "ev-k1", page: 84 }));
  });

  it("shows each verified Claim with the tick and its checks", async () => {
    render(<AnswerView text="x [1]" claims={claims} citations={[citation]} notVerified={notVerified} onOpenEvidence={() => {}} />);
    const verified = screen.getByRole("region", { name: "Verified claims" });
    // Open by default: the sources are the point of the answer.
    expect(within(verified).getByRole("button", { name: /Verified claims/ })).toHaveAttribute("aria-expanded", "true");
    // An icon and the word, in the verified tone -- never the colour alone.
    const pill = within(verified).getByText("Verified");
    expect(pill).toHaveAttribute("data-tone", "verified");
    expect(pill.querySelector("svg")).not.toBeNull();
    expect(within(verified).getByRole("button", { name: "Open source 1 on page 84" })).toHaveTextContent("Page 84");
    await userEvent.click(within(verified).getByRole("button", { name: "Checks" }));
    expect(within(verified).getByRole("list", { name: "Checks" })).toHaveTextContent("Evidence exists");
  });

  it("lists unverified Claims in their own labelled block, never inline as fact", () => {
    render(<AnswerView text="x [1]" claims={claims} citations={[citation]} notVerified={notVerified} onOpenEvidence={() => {}} />);
    const block = screen.getByRole("region", { name: "Could not verify" });
    expect(block).toHaveTextContent("FDI does not stand behind these");
    expect(block).toHaveTextContent("Other income was ₹9,999 crore");
    expect(block).toHaveTextContent("the Evidence says ₹4,402 crore");
    // Contradicted is an icon and the word, not a colour alone.
    const pill = within(block).getByText("Contradicted");
    expect(pill).toHaveAttribute("data-tone", "negative");
    expect(pill.querySelector("svg")).not.toBeNull();
    // And it is not among what FDI verified.
    expect(screen.getByRole("region", { name: "Verified claims" })).not.toHaveTextContent("9,999");
  });

  it("leaves a bracketed number that cites nothing as plain text", () => {
    render(<AnswerView text="See note [24]." claims={[]} citations={[]} notVerified={[]} onOpenEvidence={() => {}} />);
    expect(screen.getByText("See note [24].")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });
});
