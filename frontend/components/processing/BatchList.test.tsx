import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import type { Batch } from "@/lib/api/schema";
import { batch, batchDetail } from "@/test/batchFixtures";
import { V1, renderWithQuery } from "@/test/render";
import { router, server } from "@/test/setup";
import { BatchList } from "./BatchList";

const BATCHES = `${V1}/batches`;

const serve = (batches: Batch[], total = batches.length) =>
  server.use(http.get(BATCHES, () => HttpResponse.json({ batches, total })));

async function fill(name: string, limit: string) {
  await userEvent.click(await screen.findByRole("button", { name: "New Batch" }));
  const dialog = within(screen.getByRole("dialog", { name: "New Batch" }));
  if (name) await userEvent.type(dialog.getByLabelText("Name"), name);
  if (limit) await userEvent.type(dialog.getByLabelText("Spending limit in INR"), limit);
  return dialog;
}

describe("the list of Batches", () => {
  it("says what a Batch is when there is none", async () => {
    serve([]);
    renderWithQuery(<BatchList />);
    expect(screen.getByLabelText("Loading the Batches")).toBeInTheDocument();
    expect(await screen.findByText("No Batches yet")).toBeInTheDocument();
  });

  it("shows each with its state, its money and what became of its Reports", async () => {
    serve([
      batch({
        name: "IT services", status: "paused", pause_reason: "spending_limit", spent_inr: 2140,
        outcomes: { unfinished: 5, complete: 6, with_gaps: 1, stopped: 1, cancelled: 0 },
      }),
      batch({ id: "b2", name: "Draft one" }),
    ]);
    renderWithQuery(<BatchList />);
    const row = within((await screen.findByRole("link", { name: "IT services" })).closest("tr")!);
    expect(row.getByRole("link")).toHaveAttribute("href", "/processing/b1");
    expect(row.getByText("Paused: spending limit reached")).toBeInTheDocument();
    expect(row.getAllByText(/₹2,140\.00 of ₹5,000\.00/).length).toBeGreaterThan(0);
    expect(row.getAllByText(/Finished 6, with gaps 1, stopped 1, not finished 5/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("No Reports yet").length).toBeGreaterThan(0);
  });

  it("offers to try again when it did not load", async () => {
    let failing = true;
    server.use(http.get(BATCHES, () => failing
      ? HttpResponse.json({ detail: "database away" }, { status: 503 }) : HttpResponse.json({ batches: [batch()], total: 1 })));
    renderWithQuery(<BatchList />);
    expect(await screen.findByText("The Batches did not load")).toBeInTheDocument();
    failing = false;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: "Ten banks" })).toBeInTheDocument();
  });

  it("turns to the older ones", async () => {
    server.use(http.get(BATCHES, ({ request }) => {
      const offset = Number(new URL(request.url).searchParams.get("offset"));
      return HttpResponse.json({ batches: [batch({ name: offset ? "Oldest" : "Newest" })], total: 51 });
    }));
    renderWithQuery(<BatchList />);
    expect(await screen.findByText("1 to 50 of 51")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("link", { name: "Oldest" })).toBeInTheDocument();
    expect(screen.getByText("51 to 51 of 51")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });
});

describe("a new Batch", () => {
  it("needs a name and a limit, and sends nothing without them", async () => {
    serve([]);
    renderWithQuery(<BatchList />);
    const dialog = await fill("", "");
    await userEvent.click(dialog.getByRole("button", { name: "Create draft" }));
    expect(dialog.getByText("Give it a name")).toBeInTheDocument();
    expect(dialog.getByText(/^Give a limit above 0/)).toBeInTheDocument();
    expect(dialog.getByLabelText("Name")).toHaveFocus();
  });

  it("is created once and opened", async () => {
    serve([]);
    const sent: { body: unknown; key: string | null }[] = [];
    server.use(http.post(BATCHES, async ({ request }) => {
      sent.push({ body: await request.json(), key: request.headers.get("idempotency-key") });
      return HttpResponse.json(batchDetail([], { id: "b9" }), { status: 201 });
    }));
    renderWithQuery(<BatchList />);
    const dialog = await fill(" Ten banks ", "5,000");
    await userEvent.dblClick(dialog.getByRole("button", { name: "Create draft" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/processing/b9"));
    expect(sent).toEqual([{ body: { name: "Ten banks", spending_limit_inr: 5000 }, key: expect.any(String) }]);
  });

  it("is the same Batch when it is sent again after a lost answer, also from a dialog opened anew", async () => {
    serve([]);
    const keys: (string | null)[] = [];
    server.use(http.post(BATCHES, ({ request }) => {
      keys.push(request.headers.get("idempotency-key"));
      return keys.length === 1 ? HttpResponse.error() : HttpResponse.json(batchDetail([]), { status: 201 });
    }));
    renderWithQuery(<BatchList />);
    let dialog = await fill("Ten banks", "5000");
    await userEvent.click(dialog.getByRole("button", { name: "Create draft" }));
    expect(await dialog.findByText(/No answer came/)).toBeInTheDocument();
    await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    dialog = await fill("Ten banks", "5000");
    await userEvent.click(dialog.getByRole("button", { name: "Create draft" }));
    await waitFor(() => expect(router.push).toHaveBeenCalled());
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
  });

  it("cannot be cancelled while it is being created", async () => {
    serve([]);
    let answer = () => {};
    server.use(http.post(BATCHES, async () => {
      await new Promise<void>((done) => { answer = done; });
      return HttpResponse.json({ detail: "The name is taken." }, { status: 422 });
    }));
    renderWithQuery(<BatchList />);
    const dialog = await fill("Ten banks", "5000");
    await userEvent.click(dialog.getByRole("button", { name: "Create draft" }));
    expect(dialog.getByRole("button", { name: "Cancel" })).toBeDisabled();
    answer();
    expect(await dialog.findByText("The name is taken.")).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Cancel" })).toBeEnabled();
  });
});
