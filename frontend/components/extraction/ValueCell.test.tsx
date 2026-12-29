import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import type { ExtractedValue } from "@/lib/api/schema";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { ValueCell } from "./ValueCell";

const doubtful: ExtractedValue = {
  field_id: "f-rev",
  status: "needs_review",
  value: 267021,
  value_as_read: 267021,
  confidence: 0.42,
  basis: "consolidated",
  read_id: "read-1",
  provenance: { page: 84 },
  problems: [],
  review: null,
  derived_from: [],
  missing_inputs: [],
  error: null,
  read_at: null,
  stale: false,
};

const cell = (value: ExtractedValue, onOpen = vi.fn()) =>
  renderWithQuery(
    <ValueCell value={value} docId="doc-26" label="Revenue, FY2025-26"
      target={{ evidence_id: null, doc_id: "doc-26", page: 84, label: "Revenue, FY2025-26" }}
      active={false} onOpen={onOpen} />,
  );

describe("ValueCell", () => {
  it("flags a doubtful value and fades it by its confidence", () => {
    cell(doubtful);
    const figure = screen.getByText("2,67,021");
    // Flagged twice over: a dotted underline, and the status in words.
    expect(figure).toHaveClass("underline", "decoration-dotted");
    expect(screen.getByText("Needs review")).toBeVisible();
    expect(Number(figure.style.opacity)).toBeLessThan(1);
    expect(screen.getByRole("button", { name: "Accept Revenue, FY2025-26" })).toBeInTheDocument();
  });

  it("accepts a value through the review API", async () => {
    const bodies: unknown[] = [];
    server.use(
      http.post(`${V1}/extracted-values/read-1/review`, async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json({ ...doubtful, status: "accepted" });
      }),
    );
    cell(doubtful);
    await userEvent.click(screen.getByRole("button", { name: "Accept Revenue, FY2025-26" }));
    await waitFor(() => expect(bodies).toEqual([{ action: "accepted", note: "" }]));
  });

  it("corrects a value and posts the number typed", async () => {
    const bodies: unknown[] = [];
    server.use(
      http.post(`${V1}/extracted-values/read-1/review`, async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json({ ...doubtful, status: "corrected", value: 260000 });
      }),
    );
    cell(doubtful);
    await userEvent.click(screen.getByRole("button", { name: "Correct Revenue, FY2025-26" }));
    const input = screen.getByLabelText("Corrected value for Revenue, FY2025-26");
    await userEvent.clear(input);
    await userEvent.type(input, "2,60,000");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(bodies).toEqual([{ action: "corrected", value: 260000, note: "" }]));
  });

  it("names a correction that waits, and offers no second one", () => {
    const correction = {
      id: "c-1", value: 260000, note: "", user_id: "u-1", status: "waiting" as const, reason: null,
      created_at: "2026-12-27T00:00:00Z",
    };
    cell({ ...doubtful, correction });
    expect(screen.getByText("2,67,021")).toBeInTheDocument();
    expect(screen.getByText("Correction to 2,60,000 is waiting for approval")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^(Accept|Correct|Reject) / })).toBeNull();
  });

  it("says why a correction was refused, and lets it be corrected again", () => {
    const correction = {
      id: "c-1", value: 260000, note: "", user_id: "u-1", status: "refused" as const,
      reason: "Page 84 says otherwise.", created_at: "2026-12-27T00:00:00Z",
    };
    cell({ ...doubtful, correction });
    expect(screen.getByText("Correction to 2,60,000 was refused: Page 84 says otherwise.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Correct Revenue, FY2025-26" })).toBeInTheDocument();
  });

  it("keeps the value as read visible beside a correction", () => {
    cell({ ...doubtful, status: "corrected", value: 260000, value_as_read: 267021 });
    expect(screen.getByText("2,60,000")).toBeInTheDocument();
    expect(screen.getByText("as read: 2,67,021")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Accept/ })).toBeNull();
  });

  it("rejects a value: nothing replaces it, the value as read stays visible", async () => {
    const bodies: unknown[] = [];
    server.use(
      http.post(`${V1}/extracted-values/read-1/review`, async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json({ ...doubtful, status: "rejected", value: null });
      }),
    );
    cell(doubtful);
    await userEvent.click(screen.getByRole("button", { name: "Reject Revenue, FY2025-26" }));
    await waitFor(() => expect(bodies).toEqual([{ action: "rejected", note: "" }]));
  });

  it("shows a rejected value as rejected, beside the value as read", () => {
    cell({ ...doubtful, status: "rejected", value: null });
    expect(screen.getAllByText("Rejected").length).toBeGreaterThan(0);
    expect(screen.getByText("as read: 2,67,021")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Reject/ })).toBeNull();
  });

  it("offers no review when review is blocked (a draft run's value)", () => {
    renderWithQuery(
      <ValueCell value={doubtful} docId="doc-26" label="Revenue, FY2025-26" target={null}
        active={false} onOpen={vi.fn()} reviewBlocked="a dry run" />,
    );
    expect(screen.getByText("2,67,021")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^(Accept|Correct|Reject) / })).toBeNull();
  });

  it("says when FDI put a cut-off figure back, with the model's own number", () => {
    cell({ ...doubtful, status: "extracted", confidence: 0.9, value: 99883, value_as_read: 99883,
      provenance: { page: 84, snippet: "| Retained earnings | 99,883 | 88,777 |", model_value: 99 } });
    expect(screen.getByText("99,883")).toBeInTheDocument();
    expect(screen.getByText("The model returned 99, a cut-off figure. FDI took the whole one from the text it quoted.")).toBeVisible();
    expect(screen.queryByText("Needs review")).toBeNull();
  });

  it("says nothing of it for any other value", () => {
    cell(doubtful);
    expect(screen.queryByText(/The model returned/)).toBeNull();
  });

  it("opens where the value was read", async () => {
    const open = vi.fn();
    cell(doubtful, open);
    await userEvent.click(screen.getByRole("button", { name: "Show Revenue, FY2025-26 on its page" }));
    expect(open).toHaveBeenCalledWith(expect.objectContaining({ doc_id: "doc-26", page: 84 }));
  });
});
