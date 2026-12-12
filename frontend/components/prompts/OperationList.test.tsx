import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import type { RegistryDraftSummary, RegistryOperation } from "@/lib/api/schema";
import { V1, renderWithQuery } from "@/test/render";
import { router, server } from "@/test/setup";
import { OperationList } from "./OperationList";

const REGISTRY = `${V1}/admin/llm-registry`;

const context = {
  env: "local", is_admin: true, prices_as_of: "2026-12-01",
  known_prices: { "gpt-4.1": [2, 8] }, langfuse_url: null,
};

const gate = (over: Partial<RegistryDraftSummary["gate"]> = {}): RegistryDraftSummary["gate"] => ({
  approvable: false, eval_needed: true, fresh: null, latest_eval_id: null,
  latest_eval_status: null, passed: false, problems: [], ...over,
});

const draft = (over: Partial<RegistryDraftSummary> = {}): RegistryDraftSummary => ({
  kind: "prompt", name: "research", version: 4, origin: "screen", note: null,
  code_revision: null, created_by: "admin@fdi.test", updated_at: "2026-12-02T10:00:00Z",
  gate: gate(), ...over,
});

const op = (over: Partial<RegistryOperation> = {}): RegistryOperation => ({
  operation: "research.turn", eval_kind: "s1", review_only: false, drafts: [],
  prompts: [{ name: "research", version: 3, hash: "h3" }],
  model: { deployment: "gpt41", model: "gpt-4.1", temperature: 0, version: 2,
    input_usd_per_mtok: 2.5, output_usd_per_mtok: 10 },
  ...over,
});

function serve(operations: RegistryOperation[]) {
  server.use(
    http.get(`${REGISTRY}/context`, () => HttpResponse.json(context)),
    http.get(`${REGISTRY}/operations`, () => HttpResponse.json(operations)),
  );
}

const rowOf = (name: string) =>
  within(screen.getByRole("table", { name: "Operations" })).getByRole("link", { name }).closest("tr")!;

describe("OperationList", () => {
  it("OperationList renders live prompt, model and draft state per operation", async () => {
    serve([
      op({
        drafts: [draft({ gate: gate({ latest_eval_id: "e1", latest_eval_status: "passed", passed: true, fresh: true, approvable: true }) })],
      }),
      op({ operation: "synthesize", eval_kind: "s1", prompts: [{ name: "synthesize", version: 1, hash: "s1" }] }),
      op({
        operation: "semantic.classify", eval_kind: null, review_only: true,
        prompts: [{ name: "semantic", version: 2, hash: "x" }],
        model: { deployment: "mini", model: "gpt-4.1-mini", temperature: 0, version: 1, input_usd_per_mtok: 0.4, output_usd_per_mtok: 1.6 },
        drafts: [draft({ name: "semantic", version: 3, origin: "code", code_revision: "abc123",
          gate: gate({ eval_needed: false, approvable: true }) })],
      }),
      op({
        operation: "extract.field", eval_kind: "fog", prompts: [{ name: "extract_field", version: 1, hash: "e" }], model: null,
        drafts: [draft({ kind: "model", name: "extract.field", version: 2,
          gate: gate({ latest_eval_id: "e2", latest_eval_status: "failed", fresh: true }) })],
      }),
      op({
        operation: "fog.reason", eval_kind: "fog", prompts: [{ name: "fog", version: 5, hash: "f" }],
        drafts: [draft({ name: "fog", version: 6 })],
      }),
    ]);
    renderWithQuery(<OperationList />);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Prompts & models");

    await screen.findByRole("link", { name: "research.turn" });
    const research = rowOf("research.turn");
    expect(research).toHaveTextContent("research v3");
    expect(research).toHaveTextContent("gpt-4.1 (gpt41)");
    expect(research).toHaveTextContent("Prompt draft v4");
    expect(research).toHaveTextContent("Eval passed");

    const synthesize = rowOf("synthesize");
    expect(synthesize).toHaveTextContent("synthesize v1");
    expect(within(synthesize).getByText("No draft")).toBeInTheDocument();

    const semantic = rowOf("semantic.classify");
    expect(semantic).toHaveTextContent("gpt-4.1-mini (mini)");
    expect(within(semantic).getByText("Review only")).toBeInTheDocument();
    expect(within(semantic).getByText("From code")).toHaveAttribute("title", "Changed in code at abc123");
    expect(semantic).toHaveTextContent("No eval: review");

    const extract = rowOf("extract.field");
    expect(extract).toHaveTextContent("No live model");
    expect(extract).toHaveTextContent("Model draft v2");
    expect(extract).toHaveTextContent("Eval failed");

    expect(rowOf("fog.reason")).toHaveTextContent("Needs eval");
  });

  it("notes a prompt that several operations share, on each of them", async () => {
    serve([
      op({ operation: "research.turn" }),
      op({ operation: "research.plan", prompts: [{ name: "research", version: 3, hash: "h3" }] }),
    ]);
    renderWithQuery(<OperationList />);
    await screen.findByRole("link", { name: "research.turn" });
    expect(rowOf("research.turn")).toHaveTextContent("Shared with research.plan");
    expect(rowOf("research.plan")).toHaveTextContent("Shared with research.turn");
  });

  it("links each operation to itself and marks the one selected", async () => {
    serve([op(), op({ operation: "synthesize", prompts: [{ name: "synthesize", version: 1, hash: "s" }] })]);
    renderWithQuery(<OperationList selected="synthesize" />);
    const link = await screen.findByRole("link", { name: "synthesize" });
    expect(link).toHaveAttribute("href", "/prompts?op=synthesize");
    expect(link).toHaveAttribute("aria-current", "location");
    expect(screen.getByRole("link", { name: "research.turn" })).not.toHaveAttribute("aria-current");
  });

  it("filters the operations as the admin searches, and says when nothing matches", async () => {
    serve([op(), op({ operation: "synthesize", prompts: [{ name: "synthesize", version: 1, hash: "s" }] })]);
    const user = userEvent.setup();
    renderWithQuery(<OperationList />);
    await screen.findByRole("link", { name: "research.turn" });
    const search = screen.getByRole("searchbox", { name: "Search operations" });
    expect(search).toHaveAttribute("data-page-search");
    await user.type(search, "synth");
    expect(screen.queryByRole("link", { name: "research.turn" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "synthesize" })).toBeInTheDocument();
    await user.clear(search);
    await user.type(search, "nothing-like-it");
    expect(screen.getByText("No operation matches")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show all operations" }));
    expect(screen.getByRole("link", { name: "research.turn" })).toBeInTheDocument();
  });

  it("opens an operation from its row, by keyboard", async () => {
    serve([op()]);
    const user = userEvent.setup();
    renderWithQuery(<OperationList />);
    const row = (await screen.findByRole("link", { name: "research.turn" })).closest("tr")!;
    row.focus();
    await user.keyboard("{Enter}");
    expect(router.push).toHaveBeenCalledWith("/prompts?op=research.turn");
  });

  it("becomes a narrow list beside the selected operation's editor", async () => {
    serve([
      op({ drafts: [draft()] }),
      op({ operation: "synthesize", prompts: [{ name: "synthesize", version: 1, hash: "s" }] }),
    ]);
    renderWithQuery(<OperationList selected="synthesize"><p>the editor</p></OperationList>);
    const nav = await screen.findByRole("navigation", { name: "Operations" });
    const current = await within(nav).findByRole("link", { name: /synthesize/ });
    expect(current).toHaveAttribute("aria-current", "location");
    expect(current).toHaveAttribute("href", "/prompts?op=synthesize");
    expect(within(nav).getByRole("link", { name: /research\.turn/ })).toHaveTextContent("1 draft");
    expect(within(nav).getByRole("link", { name: "All operations" })).toHaveAttribute("href", "/prompts");
    expect(screen.getByText("the editor")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("shows a retry when the operations do not load", async () => {
    let calls = 0;
    server.use(
      http.get(`${REGISTRY}/context`, () => HttpResponse.json(context)),
      http.get(`${REGISTRY}/operations`, () => {
        calls += 1;
        return calls === 1 ? HttpResponse.json({ detail: "boom" }, { status: 500 }) : HttpResponse.json([op()]);
      }),
    );
    const user = userEvent.setup();
    renderWithQuery(<OperationList />);
    await user.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: "research.turn" })).toBeInTheDocument();
  });

  it("tells a non-admin the screen is not theirs, without asking for the operations", async () => {
    let asked = false;
    server.use(
      http.get(`${REGISTRY}/context`, () => HttpResponse.json({ detail: "Admins only." }, { status: 403 })),
      http.get(`${REGISTRY}/operations`, () => {
        asked = true;
        return HttpResponse.json([]);
      }),
    );
    renderWithQuery(<OperationList />);
    expect(await screen.findByText("Prompts & models is for admins")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Prompts & models");
    expect(screen.queryByText(/drafts waiting at the gate/)).not.toBeInTheDocument();
    expect(screen.queryByText("Admin")).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(asked).toBe(false);
  });

  it("shows only the title while it is still asking who the user is", async () => {
    let answer: (() => void) | null = null;
    server.use(
      http.get(`${REGISTRY}/context`, () => new Promise<Response>((resolve) => {
        answer = () => resolve(HttpResponse.json(context));
      })),
      http.get(`${REGISTRY}/operations`, () => HttpResponse.json([op()])),
    );
    renderWithQuery(<OperationList />);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Prompts & models");
    expect(screen.queryByText(/drafts waiting at the gate/)).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    await waitFor(() => expect(answer).not.toBeNull());
    answer!();
    expect(await screen.findByText(/drafts waiting at the gate/)).toBeInTheDocument();
  });

  it.each([
    ["a 401", () => HttpResponse.json({ detail: "Session expired." }, { status: 401 }), /401/],
    ["a 500", () => HttpResponse.json({ detail: "boom" }, { status: 500 }), /500/],
    ["a network error", () => HttpResponse.error(), /fetch/i],
  ])("says so when the context fails with %s, and shows no list", async (_, reply, message) => {
    server.use(http.get(`${REGISTRY}/context`, reply));
    renderWithQuery(<OperationList />);
    expect(await screen.findByRole("alert", {}, { timeout: 3000 })).toHaveTextContent(message);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByText("Prompts & models is for admins")).not.toBeInTheDocument();
  });
});
