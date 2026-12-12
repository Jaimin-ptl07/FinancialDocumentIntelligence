import { QueryClientProvider } from "@tanstack/react-query";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";

import type { RegistryOperation, RegistryPromptDetail, RegistryPromptVersion } from "@/lib/api/schema";
import { V1, renderWithQuery } from "@/test/render";
import { router, server, setPathname, setSearchParams } from "@/test/setup";
import { OperationEditor, editorHref } from "./OperationEditor";

const REGISTRY = `${V1}/admin/llm-registry`;

const context = (env: "local" | "prod" = "local") => ({
  env, is_admin: true, prices_as_of: "2026-12-01", known_prices: { "gpt-4.1": [2, 8] }, langfuse_url: null,
});

const version = (over: Partial<RegistryPromptVersion> = {}): RegistryPromptVersion => ({
  id: "v3", prompt_name: "research", version: 3, status: "live", hash: "h3",
  text: "You are a research analyst.", origin: "seed", note: null, code_revision: null, created_by: null,
  created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:00:00Z", approved_at: null,
  approved_by: null, eval_run_id: null, ...over,
});

const prompt: RegistryPromptDetail = {
  name: "research", operation: "research.turn", review_only: false, live: version(), draft: null, diff: null,
  gate: null, history: [{ ...version(), text: null }],
};

const operation = (over: Partial<RegistryOperation> = {}): RegistryOperation => ({
  operation: "research.turn", eval_kind: "s1", review_only: false, drafts: [],
  prompts: [{ name: "research", version: 3, hash: "h3" }],
  model: { deployment: "gpt41", model: "gpt-4.1", temperature: 0, version: 2, input_usd_per_mtok: 2, output_usd_per_mtok: 8 },
  ...over,
});

const DRAFT: RegistryOperation["drafts"][number] = {
  kind: "prompt", name: "research", version: 4, origin: "screen", note: null, code_revision: null,
  created_by: null, updated_at: "2026-12-02T10:00:00Z",
  gate: { approvable: false, problems: ["no eval yet"], eval_needed: true, latest_eval_id: null,
    latest_eval_status: null, passed: false, fresh: null },
};

function serve(op: RegistryOperation, env: "local" | "prod" = "local") {
  server.use(
    http.get(`${REGISTRY}/context`, () => HttpResponse.json(context(env))),
    http.get(`${REGISTRY}/operations`, () => HttpResponse.json([op])),
    http.get(`${REGISTRY}/prompts/research`, () => HttpResponse.json(prompt)),
    http.get(`${REGISTRY}/models/research.turn`, () => HttpResponse.json({
      operation: "research.turn", review_only: false, live: null, draft: null, gate: null, history: [],
    })),
    http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`, () =>
      HttpResponse.json({ estimate_inr: 12.5, items: 3, remaining_cap_inr: 300 })),
  );
}

const tab = (name: string | RegExp) => screen.findByRole("tab", { name });

afterEach(() => {
  setSearchParams("");
  setPathname("/");
});

describe("OperationEditor", () => {
  it("says what runs live and opens on the Prompt tab", async () => {
    serve(operation());
    setSearchParams("op=research.turn");
    renderWithQuery(<OperationEditor operation="research.turn" />);

    expect(await screen.findByRole("heading", { level: 2, name: "research.turn" })).toBeInTheDocument();
    const editor = screen.getByRole("region", { name: "Operation research.turn" });
    expect(editor).toHaveTextContent("research v3");
    expect(editor).toHaveTextContent("gpt-4.1 (gpt41) v2");
    expect(await tab("Prompt")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "Model" })).toHaveAttribute("aria-selected", "false");
    expect(screen.getByRole("tab", { name: "Test" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "History" })).toBeInTheDocument();
    expect(await screen.findByRole("textbox", { name: "Prompt text" })).toBeVisible();
  });

  it("keeps the tab in the address, beside the operation", async () => {
    serve(operation());
    setPathname("/prompts");
    setSearchParams("op=research.turn");
    const user = userEvent.setup();
    renderWithQuery(<OperationEditor operation="research.turn" />);

    await user.click(await tab("History"));
    expect(router.replace).toHaveBeenCalledWith("/prompts?op=research.turn&tab=history", { scroll: false });
    await user.keyboard("{Home}");
    expect(router.replace).toHaveBeenLastCalledWith("/prompts?op=research.turn", { scroll: false });
    expect(editorHref("extract.field", "test")).toBe("/prompts?op=extract.field&tab=test");
    expect(editorHref("extract.field", "prompt")).toBe("/prompts?op=extract.field");
  });

  it("opens on the tab the address names", async () => {
    serve(operation());
    setSearchParams("op=research.turn&tab=history");
    renderWithQuery(<OperationEditor operation="research.turn" />);
    expect(await tab("History")).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByRole("region", { name: "History of prompt research" })).toBeVisible();
  });

  it("keeps unsaved prompt text across a tab switch", async () => {
    serve(operation());
    setSearchParams("op=research.turn");
    const user = userEvent.setup();
    const view = renderWithQuery(<OperationEditor operation="research.turn" />);
    const text = await screen.findByRole("textbox", { name: "Prompt text" });
    await user.type(text, " Be brief.");

    setSearchParams("op=research.turn&tab=model");
    view.rerender(<QueryClientProvider client={view.client}><OperationEditor operation="research.turn" /></QueryClientProvider>);
    expect(await tab("Model")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("textbox", { name: "Prompt text", hidden: true })).toHaveValue("You are a research analyst. Be brief.");
  });

  it("the Test tab is the draft's evaluation run and approval, and says what it is not", async () => {
    serve(operation({ drafts: [DRAFT] }));
    setSearchParams("op=research.turn&tab=test");
    renderWithQuery(<OperationEditor operation="research.turn" />);

    expect(await tab("Test (1)")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText(/cannot be tried against one sample input/)).toBeInTheDocument();
    const gate = await screen.findByRole("region", { name: "Gate for prompt draft v4 (research)" });
    expect(within(gate).getByRole("heading", { name: "Evaluation run" })).toBeInTheDocument();
    expect(within(gate).getByRole("button", { name: "Run eval" })).toBeInTheDocument();
    expect(within(gate).getByRole("button", { name: "Approve" })).toBeDisabled();
  });

  it("with no draft the Test tab offers one action: edit the prompt", async () => {
    serve(operation());
    setPathname("/prompts");
    setSearchParams("op=research.turn&tab=test");
    const user = userEvent.setup();
    renderWithQuery(<OperationEditor operation="research.turn" />);

    expect(await screen.findByText("No draft to test")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Edit the prompt" }));
    expect(router.replace).toHaveBeenCalledWith("/prompts?op=research.turn", { scroll: false });
  });

  it("in prod there is no Test tab, and asking for it lands on Prompt", async () => {
    serve(operation({ drafts: [DRAFT] }), "prod");
    setSearchParams("op=research.turn&tab=test");
    renderWithQuery(<OperationEditor operation="research.turn" />);

    expect(await tab("Prompt")).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("tab", { name: /Test/ })).not.toBeInTheDocument();
    expect(screen.getByText("Read-only in prod")).toBeInTheDocument();
  });

  it("says so when the address names an operation the registry does not have", async () => {
    serve(operation());
    renderWithQuery(<OperationEditor operation="nope" />);
    expect(await screen.findByText("No such operation")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "See all operations" })).toHaveAttribute("href", "/prompts");
  });
});
