import { type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import type { Processing } from "@/lib/api/schema";
import { processingIn } from "@/test/fixtures";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { ReportProcessing } from "./ReportProcessing";

const NAME = "acme-2026.pdf";
const wrap = (client: QueryClient, ui: React.ReactElement) => <QueryClientProvider client={client}>{ui}</QueryClientProvider>;
const own = () => renderWithQuery(<ReportProcessing docId="d1" name={NAME} />);
const answers = (processing: Processing) =>
  http.get(`${V1}/reports/d1/processing`, () => HttpResponse.json(processing));
const shown = () => screen.getByRole("group", { name: `Processing of ${NAME}` });
const pill = () => shown().querySelector("[data-tone]")!;

/** Answers each Retry with the next of `replies` and keeps what was sent. */
function retries(...replies: (() => Response | Promise<Response>)[]) {
  const sent: unknown[] = [];
  server.use(
    http.post(`${V1}/reports/d1/processing/retry`, async ({ request }) => {
      sent.push(await request.json());
      return replies[Math.min(sent.length, replies.length) - 1]();
    }),
  );
  return sent;
}
const accepted = () => HttpResponse.json(processingIn("waiting", { ahead: null, message: "Waiting to start" }), { status: 202 });
const refused = (status: number, body: object) => () => HttpResponse.json({ detail: "POST is not shown", ...body }, { status });

describe("what a person sees of a Report's processing", () => {
  it.each([
    ["waiting", "Waiting", "pending"],
    ["processing", "Processing", "running"],
    ["retrying", "Retrying", "pending"],
    ["waiting_for_service", "Waiting for a service", "pending"],
    ["finished", "Finished", "positive"],
    ["with_gaps", "Finished with gaps", "warning"],
    ["stopped", "Stopped", "negative"],
  ] as const)("%s: its name, a sign and the API's own sentence", async (state, label, tone) => {
    const processing = processingIn(state);
    server.use(answers(processing));
    own();
    await waitFor(() => expect(pill()).toHaveTextContent(label));
    expect(pill()).toHaveAttribute("data-tone", tone);
    expect(pill().querySelector("svg")).not.toBeNull();
    // "Search ready. Figures ready" is what the two parts say already.
    if (state !== "finished") expect(within(shown()).getByText(processing.message)).toBeInTheDocument();
    expect(shown()).toHaveTextContent(processing.search === "ready" ? "Search ready" : "Search not ready");
    expect(shown()).toHaveTextContent(
      { ready: "Figures ready", incomplete: "Figures incomplete", not_ready: "Figures not ready", needs_confirmation: "" }[
        processing.figures
      ],
    );
  });

  it("says it is loading, then what failed, and tries again", async () => {
    server.use(http.get(`${V1}/reports/d1/processing`, () => HttpResponse.json({ detail: "psycopg: boom" }, { status: 503 })));
    own();
    expect(screen.getByText("Loading the status")).toBeInTheDocument();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The status did not load");
    expect(alert).not.toHaveTextContent("psycopg");
    server.use(answers(processingIn("finished")));
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(pill()).toHaveTextContent("Finished"));
  });

  it("says that a deleted Report is gone", async () => {
    server.use(http.get(`${V1}/reports/d1/processing`, () => HttpResponse.json({ detail: "no" }, { status: 404 })));
    own();
    expect(await screen.findByText("This Report no longer exists.")).toBeInTheDocument();
  });

  it("keeps a Report usable while it is updated, and after that failed", () => {
    const { unmount } = renderWithQuery(<ReportProcessing docId="d1" name={NAME} processing={processingIn("updating")} />);
    expect(pill()).toHaveTextContent("Updating");
    expect(pill()).toHaveAttribute("data-tone", "running");
    expect(shown()).toHaveTextContent("Search ready");
    expect(shown()).toHaveTextContent("Figures ready");
    unmount();
    renderWithQuery(<ReportProcessing docId="d1" name={NAME} processing={processingIn("update_failed")} />);
    expect(pill()).toHaveTextContent("Ready to use");
    expect(pill()).toHaveAttribute("data-tone", "positive");
    expect(shown()).toHaveTextContent("Update failed. Earlier results are still in use");
    expect(screen.getByRole("button", { name: `Retry ${NAME}` })).toBeInTheDocument();
  });

  it("lists the API's steps and everything that is missing on request", async () => {
    renderWithQuery(<ReportProcessing docId="d1" name={NAME} processing={processingIn("stopped", { gaps: ["Something missing"] })} />);
    expect(screen.queryByText("Reading the PDF")).toBeNull();
    const toggle = screen.getByRole("button", { name: /^Steps of acme-2026.pdf: 0 of 4 done$/ });
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const ocr = screen.getByText("Reading the PDF").closest("li")!;
    expect(ocr).toHaveTextContent("Stopped");
    expect(ocr).toHaveTextContent("If that fails too, tell an admin.");
    expect(screen.getByText("Something missing")).toBeInTheDocument();
  });

  it("asks nothing of its own when it is given the status, and leaves the steps out when compact", () => {
    // An unhandled request fails the test.
    renderWithQuery(<ReportProcessing docId="d1" name={NAME} compact processing={processingIn("processing")} />);
    expect(shown()).toHaveTextContent("Reading sections: 412 of 1,040");
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("announces a changed status once, and not its progress", () => {
    const view = renderWithQuery(<ReportProcessing docId="d1" name={NAME} processing={processingIn("processing")} />);
    const again = (processing: Processing) =>
      view.rerender(wrap(view.client, <ReportProcessing docId="d1" name={NAME} processing={processing} />));
    const announced = screen.getByRole("status");
    expect(announced).toBeEmptyDOMElement();
    again(processingIn("processing", { message: "Reading sections: 413 of 1,040" }));
    expect(announced).toBeEmptyDOMElement();
    again(processingIn("retrying"));
    expect(announced).toHaveTextContent(`${NAME}: Azure is busy. Trying again at 14:05 (attempt 2 of 5)`);
    again(processingIn("retrying", { message: "Azure is busy. Trying again at 14:09 (attempt 3 of 5)" }));
    expect(announced).toHaveTextContent("14:05");
  });
});

describe("Retry", () => {
  const settled = (processing: Processing, onChange?: (p: Processing | null) => void) => {
    server.use(answers(processing));
    return renderWithQuery(<ReportProcessing docId="d1" name={NAME} onChange={onChange} />);
  };
  const press = async () => userEvent.click(await screen.findByRole("button", { name: `Retry ${NAME}` }));
  const question = () => screen.findByRole("group", { name: /cost of this Retry/i });

  it("is not offered when there is nothing to retry", async () => {
    settled(processingIn("finished"));
    await waitFor(() => expect(pill()).toHaveTextContent("Finished"));
    expect(screen.queryByRole("button", { name: /Retry/ })).toBeNull();
  });

  it("starts a free one at once, and only once for a double click", async () => {
    const sent = retries(async () => {
      await new Promise((r) => setTimeout(r, 30));
      return accepted();
    });
    const onChange = vi.fn();
    settled(processingIn("stopped", { retry_cost_inr: 0, retry_cost_basis: null }), onChange);
    await userEvent.dblClick(await screen.findByRole("button", { name: `Retry ${NAME}` }));
    await waitFor(() => expect(pill()).toHaveTextContent("Waiting"));
    expect(sent).toEqual([{ accepted_cost_inr: 0 }]);
    expect(onChange).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ state: "waiting" }));
    // The button is gone: whoever used the keyboard is still at this Report.
    expect(shown()).toHaveFocus();
  });

  it("asks before one that costs money, and sends the cost it showed", async () => {
    const sent = retries(accepted);
    settled(processingIn("stopped"));
    await press();
    const asked = await question();
    expect(asked).toHaveFocus();
    expect(asked).toHaveTextContent("₹336.00");
    expect(asked).toHaveTextContent("168 pages, sent up to 2 times as Azure may charge without giving a result");
    expect(sent).toEqual([]);
    await userEvent.dblClick(within(asked).getByRole("button", { name: "Accept the cost and retry" }));
    await waitFor(() => expect(pill()).toHaveTextContent("Waiting"));
    expect(sent).toEqual([{ accepted_cost_inr: 336 }]);
  });

  it("works with the keyboard: Escape leaves the question and nothing else", async () => {
    const sent = retries(accepted);
    const outside = vi.fn();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && !e.defaultPrevented && outside();
    document.addEventListener("keydown", onKey);
    settled(processingIn("stopped"));
    const retry = await screen.findByRole("button", { name: `Retry ${NAME}` });
    retry.focus();
    await userEvent.keyboard("{Enter}");
    await question();
    await userEvent.keyboard("{Escape}");
    document.removeEventListener("keydown", onKey);
    expect(screen.queryByRole("group", { name: /cost of this Retry/i })).toBeNull();
    expect(screen.getByRole("button", { name: `Retry ${NAME}` })).toHaveFocus();
    expect(outside).not.toHaveBeenCalled();
    await userEvent.keyboard("{Enter}");
    await question();
    await userEvent.tab();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(sent).toEqual([{ accepted_cost_inr: 336 }]));
  });

  it("has an unknown cost accepted in so many words", async () => {
    const sent = retries(accepted);
    settled(processingIn("update_failed"));
    await press();
    const asked = await question();
    expect(asked).toHaveTextContent("The cost of this Retry is not known");
    expect(asked).toHaveTextContent("Not known yet: the cost of reading the sections");
    await userEvent.click(within(asked).getByRole("button", { name: "Accept the unknown cost and retry" }));
    await waitFor(() => expect(sent).toEqual([{ accept_unknown_cost: true }]));
  });

  it("shows a cost that has changed and asks again, as no error", async () => {
    const dearer = processingIn("stopped", { retry_cost_inr: 500, retry_cost_basis: "About. reading the PDF: 250 pages" });
    const sent = retries(refused(409, { reason: "cost_not_accepted", processing: dearer }), accepted);
    settled(processingIn("stopped", { retry_cost_inr: 0 }));
    await press();
    const asked = await question();
    expect(asked).toHaveTextContent("The cost has changed");
    expect(asked).toHaveTextContent("₹500.00");
    expect(asked).toHaveFocus();
    expect(screen.queryByRole("alert")).toBeNull();
    await userEvent.click(within(asked).getByRole("button", { name: "Accept the cost and retry" }));
    await waitFor(() => expect(sent).toEqual([{ accepted_cost_inr: 0 }, { accepted_cost_inr: 500 }]));
  });

  it("shows how things are when the Report is being processed already, as no error", async () => {
    retries(() => {
      server.use(answers(processingIn("processing")));
      return refused(409, { reason: "being_processed" })();
    });
    settled(processingIn("stopped", { retry_cost_inr: 0 }));
    await press();
    await waitFor(() => expect(pill()).toHaveTextContent("Processing"));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each([
    [429, "You have used up today's Retries."],
    [404, "This Report no longer exists."],
    [500, "The Retry could not be started. Try again in a moment."],
  ])("says what a %i means, and nothing technical", async (status, text) => {
    retries(refused(status, {}));
    settled(processingIn("stopped", { retry_cost_inr: 0 }));
    await press();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(text);
    expect(alert).not.toHaveTextContent("POST");
  });
});
