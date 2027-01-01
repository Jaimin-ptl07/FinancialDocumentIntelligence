import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, delay, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import type { ServiceState, StoppedRetryCost, StoppedStep } from "@/lib/api/schema";
import { V1, renderWithQuery } from "@/test/render";
import { router, server, setPathname, setSearchParams } from "@/test/setup";

import { ProcessingAdmin } from "./ProcessingAdmin";

const STOPPED = `${V1}/processing/stopped`;
const SERVICES = `${V1}/processing/services`;
const CONTEXT = `${V1}/admin/llm-registry/context`;

const step = (over: Partial<StoppedStep> = {}): StoppedStep => ({
  id: "s1", doc_id: "d1", filename: "acme-2025.pdf", company: "Acme", fiscal_year: "FY2024-25",
  step: "index", title: "Making the Report searchable", kind: "timed_out",
  problem: "Stopped while making the Report searchable, after 2 attempts. It took too long.",
  attempts: 2, stopped_at: "2027-01-01T10:00:00Z", error: "TimeoutError: milvus", error_cut: false,
  being_processed: false, ...over,
});

const service = (over: Partial<ServiceState> = {}): ServiceState => ({
  service: "azure_ocr", name: "Azure, for reading PDFs", state: "available", message: "Available",
  unavailable_since: null, retry_at: null, steps_waiting: 0, error: null, error_cut: false, ...over,
});

const kinds = (n: number) => [{ kind: "timed_out", label: "It took too long", steps: n, reports: n }];

const cost = (over: Partial<StoppedRetryCost> = {}): StoppedRetryCost => ({
  reports: 1, cost_inr: 0, unknown_cost: 0, not_now: 0, beyond_limit: 0, step_ids: ["s1"], from_batch: 0, ...over,
});

function serve(steps: StoppedStep[], services: ServiceState[] = [service()]) {
  server.use(
    http.get(CONTEXT, () => HttpResponse.json({
      env: "local", is_admin: true, prices_as_of: "2026-12-01", known_prices: {}, langfuse_url: null,
    })),
    http.get(STOPPED, () => HttpResponse.json({ steps, next_cursor: null, kinds: kinds(steps.length) })),
    http.get(SERVICES, () => HttpResponse.json({ services })),
  );
}

const table = () => screen.findByRole("table", { name: "Stopped steps" });

beforeEach(() => {
  setPathname("/processing");
  setSearchParams("tab=stopped");
});

describe("the Processing page", () => {
  it("opens on Batches, and the address says which tab", async () => {
    serve([]);
    setSearchParams("");
    server.use(http.get(`${V1}/batches`, () => HttpResponse.json({ batches: [], total: 0 })));
    renderWithQuery(<ProcessingAdmin />);
    expect(await screen.findByText("No Batches yet")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Batches" })).toHaveAttribute("aria-selected", "true");
    await userEvent.click(screen.getByRole("tab", { name: "Stopped steps" }));
    expect(router.replace).toHaveBeenCalledWith("/processing?tab=stopped", { scroll: false });
  });

  it("tells anyone but an admin that it is not for them, and asks for nothing", async () => {
    let asked = 0;
    const count = () => { asked += 1; return HttpResponse.json({}); };
    server.use(
      http.get(CONTEXT, () => HttpResponse.json({ detail: "Admins only." }, { status: 403 })),
      http.get(STOPPED, count), http.get(SERVICES, count),
    );
    renderWithQuery(<ProcessingAdmin />);
    expect(await screen.findByText("Processing is for admins")).toBeInTheDocument();
    expect(asked).toBe(0);
  });

  it("waits for the access check, and repeats it when asked", async () => {
    serve([step()]);
    let failing = true;
    server.use(http.get(CONTEXT, async () => {
      await delay(20);
      return failing ? HttpResponse.json({ detail: "bad" }, { status: 400 })
        : HttpResponse.json({ env: "local", is_admin: true, prices_as_of: "x", known_prices: {}, langfuse_url: null });
    }));
    renderWithQuery(<ProcessingAdmin />);
    expect(screen.getByLabelText("Checking your access")).toBeInTheDocument();
    expect(await screen.findByText("Could not check your access")).toBeInTheDocument();
    failing = false;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: "acme-2025.pdf" })).toBeInTheDocument();
  });

  it("says so when nothing has stopped", async () => {
    serve([]);
    renderWithQuery(<ProcessingAdmin />);
    expect(await screen.findByText("Nothing has stopped")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry chosen" })).toBeDisabled();
  });

  it("lists what stopped in plain words, and the technical error when asked", async () => {
    serve([step({ error_cut: true })]);
    renderWithQuery(<ProcessingAdmin />);
    const rows = within(await table());
    expect(await rows.findByRole("link", { name: "acme-2025.pdf" })).toHaveAttribute("href", "/documents/d1");
    expect(rows.getByText(/It took too long/)).toBeInTheDocument();
    expect(rows.queryByText("TimeoutError: milvus")).not.toBeInTheDocument();
    await userEvent.click(rows.getByRole("button", { name: /^Technical error of acme-2025.pdf/ }));
    expect(rows.getByText("TimeoutError: milvus")).toBeInTheDocument();
    expect(rows.getByText("The rest of it is not shown.")).toBeInTheDocument();
  });

  it("keeps what it has when the next page fails, and loads it when asked again", async () => {
    serve([]);
    let failing = true;
    server.use(http.get(STOPPED, ({ request }) => {
      if (!new URL(request.url).searchParams.get("cursor")) {
        return HttpResponse.json({ steps: [step()], next_cursor: "c", kinds: kinds(2) });
      }
      return failing ? HttpResponse.json({ detail: "database away" }, { status: 503 })
        : HttpResponse.json({ steps: [step({ id: "s2", filename: "beta.pdf" })], next_cursor: null, kinds: kinds(2) });
    }));
    renderWithQuery(<ProcessingAdmin />);
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByText("The next ones did not load")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "acme-2025.pdf" })).toBeInTheDocument();
    failing = false;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: "beta.pdf" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "acme-2025.pdf" })).toBeInTheDocument();
  });

  it("shows the services when the list fails, and the other way round", async () => {
    serve([step()]);
    server.use(http.get(STOPPED, () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
    const first = renderWithQuery(<ProcessingAdmin />);
    expect(await screen.findByText("Stopped steps did not load")).toBeInTheDocument();
    expect(await screen.findByText("Azure, for reading PDFs")).toBeInTheDocument();
    first.unmount();
    serve([step()]);
    server.use(http.get(SERVICES, () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
    renderWithQuery(<ProcessingAdmin />);
    expect(await screen.findByText("The services did not load")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "acme-2025.pdf" })).toBeInTheDocument();
  });

  it("shows since when a service is away and when it is tried again", async () => {
    serve([], [
      service({ state: "unavailable", message: "Unavailable", unavailable_since: "2027-01-01T08:00:00Z",
        retry_at: "2027-01-01T08:10:00Z", steps_waiting: 3, error: "503 from Azure" }),
      service({ service: "vector_store", name: "The search service", state: "not_tried", message: "Not tried" }),
    ]);
    renderWithQuery(<ProcessingAdmin />);
    const [azure, search] = (await screen.findAllByRole("heading", { level: 3 })).map((h) => within(h.closest("li")!));
    expect(azure.getByText(/^Since .*Tried again at/)).toBeInTheDocument();
    expect(azure.getByText("3 steps wait.")).toBeInTheDocument();
    expect(azure.getByText("503 from Azure")).toBeInTheDocument();
    expect(search.getByText("Not tried yet")).toBeInTheDocument();
    expect(search.queryByText(/Since/)).not.toBeInTheDocument();
  });
});

describe("the Retry of many", () => {
  it("shows the cost first, sends that very cost, and says what came of each", async () => {
    serve([step(), step({ id: "s2", doc_id: "d2", filename: "beta.pdf" }),
      step({ id: "s3", doc_id: "d3", filename: "busy.pdf", being_processed: true })]);
    const sent: unknown[] = [];
    server.use(
      http.get(`${STOPPED}/retry-cost`, ({ request }) => {
        expect(new URL(request.url).searchParams.getAll("step_id")).toEqual(["s1", "s2"]);
        return HttpResponse.json(cost({ reports: 3, cost_inr: 41.5, unknown_cost: 1, step_ids: ["s1", "s2", "s9"] }));
      }),
      http.post(`${STOPPED}/retry`, async ({ request }) => {
        sent.push(await request.json());
        return HttpResponse.json({ beyond_limit: 0, reports: [
          { doc_id: "d1", filename: "acme-2025.pdf", outcome: "started", cost_inr: 41.5 },
          { doc_id: "d2", filename: "beta.pdf", outcome: "cost_not_accepted", cost_inr: 90 },
          { doc_id: "d4", filename: "more.pdf", outcome: "added", cost_inr: 0 },
          { doc_id: "d5", filename: "held.pdf", outcome: "in_batch", cost_inr: null },
        ] });
      }),
    );
    renderWithQuery(<ProcessingAdmin />);
    const rows = within(await table());
    expect(await rows.findByRole("checkbox", { name: /busy.pdf/ })).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: "Choose all shown" }));
    await userEvent.click(screen.getByRole("button", { name: "Retry 2 chosen" }));

    const dialog = within(await screen.findByRole("dialog"));
    expect(await dialog.findByText(/41\.5/)).toBeInTheDocument();
    expect(dialog.getByText("For 1 Report the cost is not known.")).toBeInTheDocument();
    expect(sent).toEqual([]);
    await userEvent.click(dialog.getByRole("button", { name: "Retry 3 Reports" }));

    expect(await dialog.findByText("1 Report started.")).toBeInTheDocument();
    expect(dialog.getByText(/beta\.pdf: would cost more than was shown/)).toBeInTheDocument();
    expect(dialog.getByText("1 Report added to the Retry that is under way.")).toBeInTheDocument();
    expect(dialog.getByText(/held\.pdf: part of a Batch/)).toBeInTheDocument();
    expect(sent).toEqual([{ step_ids: ["s1", "s2", "s9"], accepted_cost_inr: 41.5, accepted_unknown_cost: 1 }]);
    await userEvent.click(dialog.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Retry chosen" })).toBeDisabled();
  });

  it("retries all of one kind, and nothing when it is cancelled", async () => {
    serve([step()]);
    const asked: string[] = [];
    let sent = 0;
    server.use(
      http.get(STOPPED, ({ request }) => {
        asked.push(new URL(request.url).searchParams.get("kind") ?? "");
        return HttpResponse.json({ steps: [step()], next_cursor: null, kinds: kinds(1) });
      }),
      http.get(`${STOPPED}/retry-cost`, ({ request }) => {
        expect(new URL(request.url).search).toBe("?kind=timed_out");
        return HttpResponse.json(cost());
      }),
      http.post(`${STOPPED}/retry`, () => { sent += 1; return HttpResponse.json({ reports: [], beyond_limit: 0 }); }),
    );
    renderWithQuery(<ProcessingAdmin />);
    await screen.findByRole("option", { name: "It took too long (1)" });
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "What went wrong" }), "timed_out");
    await waitFor(() => expect(asked).toContain("timed_out"));
    await userEvent.click(await screen.findByRole("button", { name: "Retry all of this kind (1)" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(await dialog.findByText("Nothing is to be paid")).toBeInTheDocument();
    await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(sent).toBe(0);
  });

  it("cannot be confirmed without a cost, and not pressed again after an error", async () => {
    serve([step()]);
    let costs = false;
    server.use(
      http.get(`${STOPPED}/retry-cost`, () => (costs ? HttpResponse.json(cost())
        : HttpResponse.json({ detail: "boom" }, { status: 500 }))),
      http.post(`${STOPPED}/retry`, () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
    );
    renderWithQuery(<ProcessingAdmin />);
    await userEvent.click(await screen.findByRole("checkbox", { name: /acme-2025.pdf/ }));
    await userEvent.click(screen.getByRole("button", { name: "Retry 1 chosen" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(await dialog.findByText("The cost could not be worked out")).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Retry" })).toBeDisabled();
    costs = true;
    await userEvent.click(dialog.getByRole("button", { name: "Try again" }));
    await userEvent.click(await dialog.findByRole("button", { name: "Retry 1 Report" }));
    expect(await dialog.findByText(/Some may have been started/)).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Retry 1 Report" })).toBeDisabled();
  });

  it.each([
    [429, "Nothing was started"],
    [503, "Some may have been started. Close this and look at the list"],
  ])("says after %i what may have happened", async (status, said) => {
    serve([step()]);
    server.use(
      http.get(`${STOPPED}/retry-cost`, () => HttpResponse.json(cost())),
      http.post(`${STOPPED}/retry`, () => HttpResponse.json({ detail: "no" }, { status })),
    );
    renderWithQuery(<ProcessingAdmin />);
    await userEvent.click(await screen.findByRole("checkbox", { name: /acme-2025.pdf/ }));
    await userEvent.click(screen.getByRole("button", { name: "Retry 1 chosen" }));
    const dialog = within(await screen.findByRole("dialog"));
    await userEvent.click(await dialog.findByRole("button", { name: "Retry 1 Report" }));
    expect(await dialog.findByText(said)).toBeInTheDocument();
  });

  it("says which are left out, and what a Batch does not pay for", async () => {
    serve([step()]);
    server.use(http.get(`${STOPPED}/retry-cost`, () => HttpResponse.json(
      cost({ reports: 98, not_now: 2, beyond_limit: 7, from_batch: 1 }))));
    renderWithQuery(<ProcessingAdmin />);
    await userEvent.click(await screen.findByRole("checkbox", { name: /acme-2025.pdf/ }));
    await userEvent.click(screen.getByRole("button", { name: "Retry 1 chosen" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(await dialog.findByText("2 Reports cannot be retried now and will be left out.")).toBeInTheDocument();
    expect(dialog.getByText(/At most 100 are retried at once\. 7 Reports will be left/)).toBeInTheDocument();
    expect(dialog.getByText(/1 Report came from a Batch\..*spending limit/)).toBeInTheDocument();
  });

  it("keeps the choice over pages, and takes no more than a hundred", async () => {
    serve([]);
    const page = (from: number) => Array.from({ length: 51 }, (_, i) => step({
      id: `s${from + i}`, doc_id: `d${from + i}`, filename: `r${from + i}.pdf` }));
    server.use(http.get(STOPPED, ({ request }) => HttpResponse.json(
      new URL(request.url).searchParams.get("cursor")
        ? { steps: page(51), next_cursor: null, kinds: kinds(102) }
        : { steps: page(0), next_cursor: "c", kinds: kinds(102) })));
    renderWithQuery(<ProcessingAdmin />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Choose all shown" }));
    expect(screen.getByText("Retry 51 chosen")).toBeEnabled();
    fireEvent.click(screen.getByText("Load more"));
    await screen.findByText("r101.pdf");
    expect(screen.getByText("Retry 51 chosen")).toBeEnabled();
    fireEvent.click(screen.getByLabelText("Choose all shown"));
    expect(screen.getByText("Retry 102 chosen").closest("button")).toBeDisabled();
    expect(screen.getByText("Choose at most 100 at once.")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/^Choose r0\.pdf/));
    fireEvent.click(screen.getByLabelText(/^Choose r1\.pdf/));
    expect(screen.getByText("Retry 100 chosen").closest("button")).toBeEnabled();
  }, 60_000);
});
