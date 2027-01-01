import { type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import type { Processing } from "@/lib/api/schema";
import { processingIn } from "@/test/fixtures";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { Announcements } from "./Announcements";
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
    expect(pill()).toHaveTextContent("Finished with gaps");
    expect(shown()).toHaveTextContent("Search ready");
    expect(shown()).toHaveTextContent("Figures ready");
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
    // The upload drawer and the row behind it follow the same Report.
    const twice = (processing: Processing) => (
      <>
        <ReportProcessing docId="d1" name={NAME} processing={processing} />
        <ReportProcessing docId="d1" name={NAME} processing={processing} />
        <ReportProcessing docId="d2" name="other.pdf" processing={processing} />
        <Announcements />
      </>
    );
    const view = renderWithQuery(twice(processingIn("processing")));
    const again = (processing: Processing) => view.rerender(wrap(view.client, twice(processing)));
    const announced = screen.getByRole("status");
    expect(announced).toBeEmptyDOMElement();
    again(processingIn("processing", { message: "Reading sections: 413 of 1,040" }));
    expect(announced).toBeEmptyDOMElement();
    again(processingIn("retrying"));
    expect([...announced.children].map((c) => c.textContent)).toEqual([
      `${NAME}: Azure is busy. Trying again at 14:05 (attempt 2 of 5)`,
      "other.pdf: Azure is busy. Trying again at 14:05 (attempt 2 of 5)",
    ]);
    again(processingIn("retrying", { message: "Azure is busy. Trying again at 14:09 (attempt 3 of 5)" }));
    expect(announced).toHaveTextContent("14:05");
  });
});

describe("a status from a newer API", () => {
  it("shows its message in a neutral pill, and leaves out a part it does not know", () => {
    const newer = processingIn("finished", { state: "paused", message: "Paused by an admin", figures: "checking" } as never);
    renderWithQuery(<ReportProcessing docId="d1" name={NAME} processing={newer} />);
    expect(pill()).toHaveTextContent("Paused by an admin");
    expect(pill()).toHaveAttribute("data-tone", "neutral");
    expect(screen.getAllByText("Paused by an admin")).toHaveLength(1);
    expect(shown()).toHaveTextContent("Search ready");
    expect(shown()).not.toHaveTextContent("Figures");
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
    const accept = within(asked).getByRole("button", { name: "Accept the cost and retry" });
    await waitFor(() => expect(accept).toBeEnabled(), { timeout: 2_000 });
    await userEvent.click(accept);
    await waitFor(() => expect(sent).toEqual([{ accepted_cost_inr: 0 }, { accepted_cost_inr: 500 }]));
  });

  it("says again that nothing started when the same cost is refused again", async () => {
    const unknown = processingIn("update_failed");
    const sent = retries(refused(409, { reason: "cost_not_accepted", processing: unknown }));
    settled(unknown);
    await press();
    const accept = () => screen.getByRole("button", { name: "Accept the unknown cost and retry" });
    await question();
    for (const times of [1, 2]) {
      await waitFor(() => expect(accept()).toBeEnabled(), { timeout: 2_000 });
      await userEvent.click(accept());
      await waitFor(() => expect(sent).toHaveLength(times));
      await waitFor(async () => expect(await question()).toHaveFocus());
      expect(await question()).toHaveTextContent("Nothing has been started");
      // It is the same cost: saying that it changed would be untrue.
      expect(await question()).not.toHaveTextContent("has changed");
      expect(accept()).toBeDisabled();
    }
  });

  it("does not take the second click of a slow double click for a cost nobody has read", async () => {
    const dearer = processingIn("stopped", { retry_cost_inr: 5000 });
    const sent = retries(refused(409, { reason: "cost_not_accepted", processing: dearer }), accepted);
    settled(processingIn("stopped"));
    await press();
    const accept = () => screen.getByRole("button", { name: "Accept the cost and retry" });
    await question();
    await userEvent.click(accept());
    await screen.findByText(/₹5,000.00/);
    await new Promise((resolve) => setTimeout(resolve, 300));
    await userEvent.click(accept());
    expect(accept()).toBeDisabled();
    expect(sent).toEqual([{ accepted_cost_inr: 336 }]);
  });

  it("keeps the question open for a double click on Retry", async () => {
    settled(processingIn("stopped"));
    await userEvent.dblClick(await screen.findByRole("button", { name: `Retry ${NAME}` }));
    expect(await question()).toBeInTheDocument();
  });

  it("sends the cost it showed, also when the status has changed since", async () => {
    const sent = retries(accepted);
    const at = (inr: number) => <ReportProcessing docId="d1" name={NAME} processing={processingIn("stopped", { retry_cost_inr: inr })} />;
    const view = renderWithQuery(at(336));
    await press();
    view.rerender(wrap(view.client, at(5000)));
    expect(await question()).toHaveTextContent("₹336.00");
    await userEvent.click(screen.getByRole("button", { name: "Accept the cost and retry" }));
    await waitFor(() => expect(sent).toEqual([{ accepted_cost_inr: 336 }]));
  });

  it("closes the question when there is nothing to retry any more, and keeps the keyboard's place", async () => {
    const at = (processing: Processing) => <ReportProcessing docId="d1" name={NAME} processing={processing} />;
    const view = renderWithQuery(at(processingIn("stopped")));
    await press();
    await question();
    view.rerender(wrap(view.client, at(processingIn("processing"))));
    expect(screen.queryByRole("group", { name: /cost of this Retry/i })).toBeNull();
    expect(shown()).toHaveFocus();
  });

  it("follows the Report again once it is retried", async () => {
    retries(() => {
      server.use(answers(processingIn("finished")));
      return accepted();
    });
    settled(processingIn("stopped", { retry_cost_inr: 0 }));
    await press();
    await waitFor(() => expect(pill()).toHaveTextContent("Waiting"));
    await waitFor(() => expect(pill()).toHaveTextContent("Finished"), { timeout: 4_000 });
  });

  describe("the key that is sent with it", () => {
    const keysOf = (...replies: (() => Response)[]) => {
      const keys: (string | null)[] = [];
      server.use(http.post(`${V1}/reports/d1/processing/retry`, ({ request }) => {
        keys.push(request.headers.get("idempotency-key"));
        return replies[Math.min(keys.length, replies.length) - 1]();
      }));
      return keys;
    };
    const stopped = processingIn("stopped", { retry_cost_inr: 0 });

    it("is the same again when no answer came and the Report has not moved", async () => {
      const keys = keysOf(() => HttpResponse.error());
      settled(stopped);
      await press();
      await screen.findByRole("alert");
      await press();
      await waitFor(() => expect(keys).toHaveLength(2));
      expect(keys[0]).toBeTruthy();
      expect(keys[1]).toBe(keys[0]);
    });

    it("is the same again when the first press is still being worked on, and that is said", async () => {
      const keys = keysOf(refused(409, { reason: "request_in_progress" }), accepted);
      settled(stopped);
      await press();
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "This Retry is still being started. Try again in a moment.");
      await press();
      await waitFor(() => expect(keys).toHaveLength(2));
      expect(keys[1]).toBe(keys[0]);
    });

    it("is another once the Report has stopped again", async () => {
      const keys = keysOf(() => {
        server.use(answers(processingIn("processing")));
        return HttpResponse.error();
      });
      const { client } = settled(stopped);
      await press();
      await waitFor(() => expect(pill()).toHaveTextContent("Processing"));
      client.setQueryData(["processing", "d1"], stopped);
      await press();
      await waitFor(() => expect(keys).toHaveLength(2));
      expect(keys[1]).not.toBe(keys[0]);
    });

    it("is another for a cost that is accepted anew", async () => {
      const dearer = processingIn("stopped", { retry_cost_inr: 7 });
      const keys = keysOf(refused(409, { reason: "cost_not_accepted", processing: dearer }), accepted);
      settled(stopped);
      await press();
      await waitFor(() => expect(screen.getByRole("button", { name: "Accept the cost and retry" })).toBeEnabled(), { timeout: 3_000 });
      await userEvent.click(screen.getByRole("button", { name: "Accept the cost and retry" }));
      await waitFor(() => expect(keys).toHaveLength(2));
      expect(keys[1]).not.toBe(keys[0]);
    });
  });

  it("shows a Retry that did start though its answer was lost", async () => {
    retries(() => {
      server.use(answers(processingIn("processing")));
      return HttpResponse.error();
    });
    settled(processingIn("stopped", { retry_cost_inr: 0 }));
    await press();
    await waitFor(() => expect(pill()).toHaveTextContent("Processing"));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("does not claim that nothing started when it cannot tell", async () => {
    retries(() => {
      server.use(http.get(`${V1}/reports/d1/processing`, () => HttpResponse.error()));
      return HttpResponse.error();
    });
    settled(processingIn("stopped", { retry_cost_inr: 0 }));
    await press();
    expect(await screen.findByRole("alert")).toHaveTextContent("No answer came, so the Retry may have started.");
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
    const retry = screen.queryByRole("button", { name: `Retry ${NAME}` });
    await waitFor(() => expect(retry ?? shown()).toHaveFocus());
  });
});
