import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, delay, http } from "msw";
import { describe, expect, it } from "vitest";

import type { BatchDetail as Detail } from "@/lib/api/schema";
import { batch, batchDetail, batchReport } from "@/test/batchFixtures";
import { processingIn } from "@/test/fixtures";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { Announcements } from "./Announcements";
import { BatchDetail } from "./BatchDetail";

const ONE = `${V1}/batches/b1`;
type Answer = Detail | Response;
const asResponse = (a: Answer) => (a instanceof Response ? a : HttpResponse.json(a));
const refusal = (body: object, status = 409) => HttpResponse.json({ detail: "refused", ...body }, { status });

/** The Batch as the server has it. Each action answers, and leaves, what it is given. */
function serve(first: Detail, actions: Record<string, (body: unknown) => Answer> = {}) {
  const state = { batch: first, sent: [] as { action: string; body: unknown; key: string | null }[], offsets: [] as string[] };
  const act = async (action: string, request: Request) => {
    const text = await request.text();
    const body = text ? (JSON.parse(text) as unknown) : null;
    state.sent.push({ action, body, key: request.headers.get("idempotency-key") });
    await delay(10);
    const answer = actions[action](body);
    if (!(answer instanceof Response)) state.batch = answer;
    return asResponse(answer);
  };
  server.use(
    http.get(ONE, ({ request }) => {
      state.offsets.push(new URL(request.url).searchParams.get("offset") ?? "0");
      return HttpResponse.json(state.batch);
    }),
    http.patch(ONE, ({ request }) => act("change", request)),
    ...["start", "pause", "resume"].map((name) => http.post(`${ONE}/${name}`, ({ request }) => act(name, request))),
    http.post(`${ONE}/reports/:doc/retry`, ({ request }) => act("retry", request)),
    http.delete(`${ONE}/reports/:doc`, ({ request }) => act("remove", request)),
    http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [] })),
  );
  return state;
}

const show = () => renderWithQuery(<><BatchDetail batchId="b1" /><Announcements /></>);
const press = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));

describe("a Batch", () => {
  it("is loading, then says so when there is none", async () => {
    server.use(http.get(ONE, () => HttpResponse.json({ detail: "no Batch b1" }, { status: 404 })));
    show();
    expect(screen.getByLabelText("Loading the Batch")).toBeInTheDocument();
    expect(await screen.findByText("There is no such Batch")).toBeInTheDocument();
  });

  it("offers to try again when it did not load", async () => {
    server.use(http.get(ONE, () => HttpResponse.json({ detail: "away" }, { status: 503 })));
    show();
    expect(await screen.findByText("The Batch did not load")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("keeps what it has when a later look fails, and says it may be out of date", async () => {
    const state = serve(batchDetail([batchReport(1)], { status: "running" }));
    const { client } = show();
    await screen.findByText("bank-1.pdf");
    expect(state.offsets).toEqual(["0"]);
    server.use(http.get(ONE, () => HttpResponse.json({ detail: "away" }, { status: 503 })));
    await client.invalidateQueries();
    expect(await screen.findByText(/This may be out of date/)).toBeInTheDocument();
    expect(screen.getByText("bank-1.pdf")).toBeInTheDocument();
  });

  it("shows its money, its counts and each Report's status, time and cost", async () => {
    serve(batchDetail([
      batchReport(1, { outcome: "complete", minutes: 38, cost_inr: 412, processing: processingIn("finished") }),
      batchReport(2, { outcome: "stopped", minutes: 125.4, processing: processingIn("stopped") }),
      batchReport(3, { processing: processingIn("processing") }),
      batchReport(4, { doc_id: null, outcome: "cancelled", cost_inr: 9, processing: null }),
    ], { status: "running", spent_inr: 2140 }));
    show();
    expect(await screen.findByText(/Spent ₹2,140\.00 of ₹5,000\.00 limit/)).toBeInTheDocument();
    const counts = within(screen.getByRole("list", { name: "What became of the Reports" }));
    expect(counts.getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Finished 1", "With gaps 0", "Stopped 1", "Processing 1", "Waiting 0", "Deleted 1"]);
    const row = (name: string) => within(screen.getByText(name).closest("tr")!);
    expect(row("bank-1.pdf").getByRole("link")).toHaveAttribute("href", "/documents/d1");
    expect(row("bank-1.pdf").getByText("38 min")).toBeInTheDocument();
    expect(row("bank-1.pdf").getByText("₹412.00")).toBeInTheDocument();
    expect(row("bank-2.pdf").getByText("2 h 5 min")).toBeInTheDocument();
    expect(row("bank-2.pdf").getByText("This PDF could not be read. Upload another copy")).toBeInTheDocument();
    expect(row("bank-4.pdf").getByText("Deleted")).toBeInTheDocument();
    expect(row("bank-4.pdf").queryByRole("link")).toBeNull();
  });

  it("tells how the Batch left a Report that has changed since", async () => {
    serve(batchDetail([batchReport(1, { outcome: "stopped", processing: processingIn("finished") })], { status: "finished" }));
    show();
    expect(await screen.findByText("In this Batch it ended: Stopped")).toBeInTheDocument();
  });

  it("turns to its other Reports", async () => {
    const state = serve(batchDetail([batchReport(1)], { status: "finished", outcomes: { ...batch().outcomes, complete: 51 } }));
    show();
    expect(await screen.findByText("1 to 50 of 51")).toBeInTheDocument();
    await press("Next");
    await waitFor(() => expect(state.offsets).toEqual(["0", "50"]));
    expect(await screen.findByText("51 to 51 of 51")).toBeInTheDocument();
  });
});

describe("Start", () => {
  it("needs a Report", async () => {
    serve(batchDetail([]));
    show();
    expect(await screen.findByRole("button", { name: "Start" })).toBeDisabled();
    expect(screen.getByText("Add a Report before you start it.")).toBeInTheDocument();
  });

  it("needs a limit", async () => {
    serve(batchDetail([batchReport(1)], { spending_limit_inr: 0 }));
    show();
    expect(await screen.findByRole("button", { name: "Start" })).toBeDisabled();
    expect(screen.getByText("Set a spending limit before you start it.")).toBeInTheDocument();
  });

  it("tells the estimate and the limit first, and starts once", async () => {
    const draft = batchDetail([batchReport(1), batchReport(2)]);
    const state = serve(draft, { start: () => ({ ...draft, status: "running" }) });
    show();
    expect(await screen.findByText(/at most about ₹1,000\.00/)).toBeInTheDocument();
    await press("Start");
    const dialog = within(screen.getByRole("dialog", { name: "Start this Batch?" }));
    expect(dialog.getByText(/at most about ₹1,000\.00/)).toBeInTheDocument();
    expect(dialog.getByText(/questions to the models/)).toBeInTheDocument();
    expect(dialog.getByText(/stops at its limit of ₹5,000\.00/)).toBeInTheDocument();
    expect(state.sent).toEqual([]);
    await userEvent.dblClick(dialog.getByRole("button", { name: "Start 2 Reports" }));
    expect(await screen.findByRole("button", { name: "Pause" })).toHaveFocus();
    expect(state.sent).toEqual([{ action: "start", body: null, key: expect.any(String) }]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("Ten banks: Running");
  });

  it("warns of an estimate above the limit", async () => {
    serve(batchDetail([batchReport(1)], { spending_limit_inr: 100 }));
    show();
    await press("Start");
    expect(screen.getByText(/That may be more than the limit/)).toBeInTheDocument();
  });

  it("does not claim that nothing started when no answer came, and uses the same key again", async () => {
    const draft = batchDetail([batchReport(1)]);
    let times = 0;
    const state = serve(draft, {
      start: () => { times += 1; return times === 1 ? HttpResponse.error() : { ...draft, status: "running" }; },
    });
    show();
    await press("Start");
    await press("Start 1 Report");
    expect(await screen.findByText(/No answer came, so it may have started/)).toBeInTheDocument();
    await press("Start 1 Report");
    await screen.findByRole("button", { name: "Pause" });
    expect(state.sent[0].key).toBe(state.sent[1].key);
  });
});

describe("Pause and Resume", () => {
  it("send one request each, and keep the keyboard's place", async () => {
    const running = batchDetail([batchReport(1)], { status: "running" });
    const state = serve(running, {
      pause: () => ({ ...running, status: "paused", pause_reason: "person" }), resume: () => running,
    });
    show();
    await userEvent.dblClick(await screen.findByRole("button", { name: "Pause" }));
    expect(await screen.findByText(/^Paused by a person/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Resume" })).toHaveFocus();
    await userEvent.dblClick(screen.getByRole("button", { name: "Resume" }));
    expect(await screen.findByRole("button", { name: "Pause" })).toHaveFocus();
    expect(state.sent.map((s) => s.action)).toEqual(["pause", "resume"]);
  });

  it("says what the API says when it refuses, until the Batch is in another state", async () => {
    const said = "The Batch has finished. Only one that is running can be paused.";
    const state = serve(batchDetail([batchReport(1)], { status: "running" }), { pause: () => refusal({ detail: said }) });
    const { client } = show();
    await press("Pause");
    expect(await screen.findByText(said)).toBeInTheDocument();
    state.batch = batchDetail([batchReport(1, { outcome: "complete" })], { status: "finished" });
    await client.invalidateQueries();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Pause" })).toBeNull());
    expect(screen.queryByText(said)).toBeNull();
  });

  it("does not leave 'press again' beside a button that has become another", async () => {
    const paused = batchDetail([batchReport(1)], { status: "paused", pause_reason: "person" });
    const state = serve(paused, {
      resume: () => { state.batch = { ...paused, status: "running", pause_reason: null }; return HttpResponse.error(); },
    });
    show();
    await press("Resume");
    await screen.findByRole("button", { name: "Pause" });
    await waitFor(() => expect(screen.queryByText(/safe to press again/)).toBeNull());
  });

  it("shows a Pause that failed after a Start whose answer was lost", async () => {
    const draft = batchDetail([batchReport(1)]);
    const state = serve(draft, {
      start: () => { state.batch = { ...draft, status: "running" }; return HttpResponse.error(); },
      pause: () => HttpResponse.error(),
    });
    show();
    await press("Start");
    await press("Start 1 Report");
    await press("Pause");
    expect(await screen.findByText(/may have been paused/)).toBeInTheDocument();
  });

  it("are not pressed again by a key that is held down", async () => {
    serve(batchDetail([batchReport(1)], { status: "running" }));
    show();
    const button = await screen.findByRole("button", { name: "Pause" });
    expect(fireEvent.keyDown(button, { key: "Enter" })).toBe(true);
    expect(fireEvent.keyDown(button, { key: "Enter", repeat: true })).toBe(false);
    // Tab held down goes past it.
    expect(fireEvent.keyDown(button, { key: "Tab", repeat: true })).toBe(true);
  });

  it("leave the reader on the page of Reports that is shown", async () => {
    const outcomes = { ...batch().outcomes, unfinished: 51 };
    const running = batchDetail([batchReport(1)], { status: "running", outcomes });
    const second = { ...running, reports: [batchReport(51, { outcome: "stopped", processing: processingIn("stopped") })] };
    const state = serve(running, {
      pause: () => { state.batch = { ...second, status: "paused", pause_reason: "person" }; return HttpResponse.json({ ...running, status: "paused", pause_reason: "person" }); },
      retry: () => HttpResponse.json(processingIn("waiting"), { status: 202 }),
    });
    show();
    await screen.findByText("bank-1.pdf");
    state.batch = second;
    await press("Next");
    await screen.findByText("bank-51.pdf");
    await press("Pause");
    await screen.findByText(/^Paused by a person/);
    expect(screen.getByText("bank-51.pdf")).toBeInTheDocument();
    await press("Retry bank-51.pdf");
    await press("Accept the cost and retry");
    await waitFor(() => expect(state.sent.map((s) => s.action)).toEqual(["pause", "retry"]));
    expect(screen.getByText("bank-51.pdf")).toBeInTheDocument();
    expect(screen.getByText("51 to 51 of 51")).toBeInTheDocument();
    expect(new Set(state.offsets.slice(1))).toEqual(new Set(["50"]));
  });
});

describe("the spending limit", () => {
  const atLimit = (over: Partial<Detail> = {}) =>
    batchDetail([batchReport(1)], {
      status: "paused", pause_reason: "spending_limit", spent_inr: 4990, more_needed_inr: 326.5, ...over,
    });

  it("offers to raise it to what is enough, and says that Resume comes after", async () => {
    const state = serve(atLimit(), { change: () => atLimit({ spending_limit_inr: 5326.5, more_needed_inr: null }) });
    show();
    expect((await screen.findAllByText("Paused: spending limit reached")).length).toBeGreaterThan(0);
    expect(screen.getByText(/Raise the limit to at least ₹5,326\.50, then press Resume/)).toBeInTheDocument();
    await press("Raise the limit");
    const dialog = within(screen.getByRole("dialog", { name: "Spending limit" }));
    const input = dialog.getByLabelText("Spending limit in INR");
    expect(input).toHaveValue("5326.5");
    expect(dialog.getByText(/Nothing is resumed by this/)).toBeInTheDocument();
    await userEvent.clear(input);
    await userEvent.type(input, "5100");
    expect(dialog.getByText(/Less than the ₹5,326\.50/)).toBeInTheDocument();
    await userEvent.clear(input);
    await userEvent.type(input, "5,326.50");
    await userEvent.click(dialog.getByRole("button", { name: "Save limit" }));
    expect(await screen.findByText(/There is room under the limit again/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Resume" })).toBeEnabled();
    expect(state.sent).toEqual([{ action: "change", body: { spending_limit_inr: 5326.5 }, key: null }]);
  });

  it("tells how much is missing when Resume is refused", async () => {
    serve(atLimit({ more_needed_inr: null }), {
      resume: () => refusal({ reason: "spending_limit", more_needed_inr: 12.25, detail: "The next PDF does not fit." }),
    });
    show();
    await press("Resume");
    expect(await screen.findByText("The next PDF does not fit.")).toBeInTheDocument();
    await press("Raise the limit");
    expect(screen.getByLabelText("Spending limit in INR")).toHaveValue("5012.25");
  });

  it("says so when Resume ended a person's pause and the Batch still waits", async () => {
    const mine = atLimit({ pause_reason: "person" });
    serve(mine, { resume: () => atLimit() });
    show();
    expect(await screen.findByText(/^Paused by a person/)).toBeInTheDocument();
    await press("Resume");
    // On the page, and for a screen reader.
    await waitFor(() =>
      expect(screen.getAllByText(/Your Resume ended the pause, but the Batch now waits at its spending limit/)).toHaveLength(2));
  });

  it("is one change at a time: nothing else can be pressed meanwhile", async () => {
    const running = batchDetail([batchReport(1)], { status: "running" });
    let answer = () => {};
    const state = serve(running);
    server.use(
      http.post(`${ONE}/pause`, async () => { await new Promise<void>((done) => { answer = done; }); return HttpResponse.json(running); }),
      http.patch(ONE, async () => { await new Promise<void>((done) => { answer = done; }); return HttpResponse.json(running); }),
    );
    show();
    await press("Pause");
    expect(screen.getByRole("button", { name: "Change limit" })).toBeDisabled();
    answer();
    await waitFor(() => expect(screen.getByRole("button", { name: "Change limit" })).toBeEnabled());
    await press("Change limit");
    await press("Save limit");
    expect(screen.getByRole("button", { name: "Pause" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    answer();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("button", { name: "Change limit" })).toHaveFocus();
    expect(state.sent).toEqual([]);
  });

  it("does not claim a limit was saved that was not sent", async () => {
    const shown = batchDetail([batchReport(1, { outcome: "stopped", processing: processingIn("stopped") })], { status: "running" });
    const state = serve(shown, {
      retry: () => refusal({ reason: "spending_limit", more_needed_inr: 30 }), change: () => shown,
    });
    let answer = () => {};
    server.use(http.post(`${ONE}/pause`, async () => { await new Promise<void>((done) => { answer = done; }); return HttpResponse.json(shown); }));
    show();
    await press("Retry bank-1.pdf");
    await press("Accept the cost and retry");
    await screen.findByRole("button", { name: "Raise the limit for this Retry" });
    await press("Pause");
    await press("Raise the limit for this Retry");
    await press("Save limit");
    expect(await screen.findByText(/Another change of the Batch is under way/)).toBeInTheDocument();
    answer();
    await waitFor(() => expect(screen.getByRole("button", { name: "Pause", hidden: true })).toBeEnabled());
    await press("Save limit");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(state.sent.map((s) => s.action)).toEqual(["retry", "change"]);
  });

  it("stays open when it was not saved, and says why", async () => {
    serve(atLimit(), { change: () => refusal({ detail: "The limit is too high." }, 422) });
    show();
    await press("Raise the limit");
    await press("Save limit");
    const dialog = within(screen.getByRole("dialog", { name: "Spending limit" }));
    expect(await dialog.findByText("The limit is too high.")).toBeInTheDocument();
    expect(dialog.getByLabelText("Spending limit in INR")).toHaveValue("5326.5");
    expect(dialog.getByLabelText("Spending limit in INR")).toHaveFocus();
  });

  it("shows the amount as it was read", async () => {
    serve(atLimit());
    show();
    await press("Raise the limit");
    const input = screen.getByLabelText("Spending limit in INR");
    await userEvent.clear(input);
    await userEvent.type(input, "1,00,000");
    expect(screen.getByText(/Read as ₹1,00,000\.00/)).toBeInTheDocument();
  });

  it("does not ask for more once it was raised by somebody else", async () => {
    const state = serve(atLimit({ spending_limit_inr: 100, spent_inr: 90, more_needed_inr: null }), {
      resume: () => refusal({ reason: "spending_limit", more_needed_inr: 50 }),
    });
    const { client } = show();
    await press("Resume");
    expect(await screen.findByText(/at least ₹150\.00/)).toBeInTheDocument();
    state.batch = { ...state.batch, spending_limit_inr: 150 };
    await client.invalidateQueries();
    expect(await screen.findByText(/There is room under the limit again/)).toBeInTheDocument();
  });

  it("forgets what a Retry needed when raising it is cancelled", async () => {
    const shown = batchDetail([batchReport(1, { outcome: "stopped", processing: processingIn("stopped") })], { status: "running" });
    serve(shown, { retry: () => refusal({ reason: "spending_limit", more_needed_inr: 30 }) });
    show();
    await press("Retry bank-1.pdf");
    await press("Accept the cost and retry");
    await press("Raise the limit for this Retry");
    expect(screen.getByLabelText("Spending limit in INR")).toHaveValue("5030");
    await press("Cancel");
    await press("Change limit");
    expect(screen.getByLabelText("Spending limit in INR")).toHaveValue("5000");
  });

  it("lets a person also hold what is free", async () => {
    const state = serve(atLimit(), { pause: () => atLimit({ pause_reason: "person" }) });
    show();
    await press("Pause the free steps too");
    expect(await screen.findByText(/^Paused by a person/)).toBeInTheDocument();
    expect(state.sent.map((s) => s.action)).toEqual(["pause"]);
  });
});

describe("the Reports of a Batch", () => {
  const stopped = batchDetail(
    [batchReport(1, { outcome: "stopped", processing: processingIn("stopped") })], { status: "finished" });

  it("are retried with the Batch's money, after the cost is accepted", async () => {
    const state = serve(stopped, { retry: () => HttpResponse.json(processingIn("waiting"), { status: 202 }) });
    show();
    await press("Retry bank-1.pdf");
    expect(screen.getByText("₹336.00")).toBeInTheDocument();
    expect(state.sent).toEqual([]);
    state.batch = batchDetail([batchReport(1, { processing: processingIn("waiting") })], { status: "running" });
    await press("Accept the cost and retry");
    expect(await screen.findByText("Waiting to start. 3 Reports ahead")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Pause" })).toBeInTheDocument();
    expect(state.sent).toEqual([{ action: "retry", body: { accepted_cost_inr: 336 }, key: expect.any(String) }]);
  });

  it("say what the limit lacks when a Retry does not fit, and offer to raise it", async () => {
    const state = serve(stopped, {
      retry: () => refusal({ reason: "spending_limit", more_needed_inr: 30, detail: "The Batch has used all." }),
    });
    show();
    await press("Retry bank-1.pdf");
    await press("Accept the cost and retry");
    expect(await screen.findByText(/The Batch has no room under its spending limit/)).toBeInTheDocument();
    expect(state.sent).toHaveLength(1);
    await press("Raise the limit for this Retry");
    expect(screen.getByLabelText("Spending limit in INR")).toHaveValue("5030");
  });

  it("say so when another Batch has the Report", async () => {
    serve(stopped, { retry: () => refusal({ reason: "in_batch", detail: 'The Report is part of the Batch "IT", which is running' }) });
    show();
    await press("Retry bank-1.pdf");
    await press("Accept the cost and retry");
    expect(await screen.findByText(/part of the Batch "IT", which is running/)).toBeInTheDocument();
  });

  it("leave a draft only", async () => {
    const draft = batchDetail([batchReport(1), batchReport(2)]);
    const state = serve(draft, { remove: () => new HttpResponse(null, { status: 204 }) });
    show();
    await screen.findByText("bank-1.pdf");
    state.batch = batchDetail([batchReport(2)]);
    await press("Remove bank-1.pdf from the Batch");
    await waitFor(() => expect(screen.queryByText("bank-1.pdf")).toBeNull());
    expect(state.sent.map((s) => s.action)).toEqual(["remove"]);
  });

  it("cannot be removed once it runs", async () => {
    serve(batchDetail([batchReport(1)], { status: "running" }));
    show();
    await screen.findByText("bank-1.pdf");
    expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Add Reports" })).toBeNull();
  });
});
