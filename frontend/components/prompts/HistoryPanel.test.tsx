import { QueryClientProvider } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import type {
  RegistryModelConfig, RegistryOperation, RegistryPromptDetail, RegistryPromptVersion,
} from "@/lib/api/schema";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { EvalPanels } from "./EvalPanel";
import { HistoryPanel, HistoryPanels } from "./HistoryPanel";
import { ModelDraft } from "./ModelDraft";
import { PROD_NOTE, PromptDrafts } from "./PromptDraft";

const REGISTRY = `${V1}/admin/llm-registry`;

const context = (env: "local" | "prod" = "local") => ({
  env, is_admin: true, prices_as_of: "2026-12-01", known_prices: { "gpt-4.1": [2, 8] }, langfuse_url: null,
});

const version = (over: Partial<RegistryPromptVersion> = {}): RegistryPromptVersion => ({
  id: "v3", prompt_name: "research", version: 3, status: "live", hash: "h3", text: null,
  origin: "screen", note: "tighter citations", code_revision: null, created_by: "u1",
  created_by_email: "maker@example.com", created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z", approved_at: "2026-12-10T10:00:00Z", approved_by: "u2",
  approved_by_email: "owner@example.com", eval_run_id: "e3", promotion_evidence: null, ...over,
});

const history = (live: number) => [
  version({ id: "v5", version: 5, status: "discarded", approved_at: null, approved_by: null,
    approved_by_email: null, eval_run_id: null, note: "abandoned" }),
  version({ id: "v3", version: 3, status: live === 3 ? "live" : "retired" }),
  version({ id: "v2", version: 2, status: live === 2 ? "live" : "retired", origin: "import", eval_run_id: null,
    promotion_evidence: { id: "e2", verdict: { passed: true, drops: [], regressed_items: ["q9"] }, scores: null,
      versions: { draft: { "prompt:research": 2 } } } }),
  version({ id: "v1", version: 1, status: "retired", origin: "seed", approved_by_email: null, eval_run_id: null,
    note: null }),
];

const prompt = (live: number): RegistryPromptDetail => {
  const rows = history(live);
  return { name: "research", operation: "research.turn", review_only: false,
    live: rows.find((r) => r.status === "live") ?? null, draft: null, diff: null, gate: null, history: rows };
};

const modelConfig = (over: Partial<RegistryModelConfig> = {}): RegistryModelConfig => ({
  id: "m1", operation: "research.turn", version: 1, status: "live", deployment: "gpt41", model: "gpt-4.1",
  temperature: 0, input_usd_per_mtok: 2, output_usd_per_mtok: 8, origin: "seed", note: null,
  created_by: null, created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:00:00Z",
  approved_at: null, approved_by: null, eval_run_id: null, ...over,
});

const OPERATION: RegistryOperation = {
  operation: "research.turn", review_only: false, eval_kind: "s1",
  prompts: [{ name: "research", version: 3, hash: "h3" }],
  model: { deployment: "gpt41", model: "gpt-4.1", temperature: 0, input_usd_per_mtok: 2, output_usd_per_mtok: 8, version: 1 },
  drafts: [{ kind: "prompt", name: "research", version: 6, origin: "screen", note: null, code_revision: null,
    created_by: null, updated_at: "2026-12-02T10:00:00Z", gate: { approvable: true, problems: [], eval_needed: true,
      latest_eval_id: null, latest_eval_status: null, passed: true, fresh: true } }],
};

function serve(env: "local" | "prod" = "local") {
  let live = 3;
  const rolledBack: unknown[] = [];
  server.use(
    http.get(`${REGISTRY}/context`, () => HttpResponse.json(context(env))),
    http.get(`${REGISTRY}/operations`, () => HttpResponse.json([OPERATION])),
    http.get(`${REGISTRY}/prompts/research`, () => HttpResponse.json(prompt(live))),
    http.get(`${REGISTRY}/models/research.turn`, () => HttpResponse.json({
      operation: "research.turn", review_only: false, live: modelConfig(), draft: null, gate: null,
      history: [modelConfig(), modelConfig({ id: "m0", version: 0, status: "retired" })],
    })),
    http.post(`${REGISTRY}/prompt/research/rollback`, async ({ request }) => {
      const body = (await request.json()) as { version: number };
      rolledBack.push(body);
      live = body.version;
      return HttpResponse.json({ kind: "prompt", name: "research", version: body.version, status: "live" });
    }),
  );
  return rolledBack;
}

const promptHistory = () => screen.findByRole("region", { name: "History of prompt research" });

describe("HistoryPanels", () => {
  it("lists every version with its status, origin, approver, note, eval and evidence", async () => {
    serve();
    renderWithQuery(<HistoryPanels operation="research.turn" />);

    const panel = await promptHistory();
    const rows = within(panel).getAllByRole("row");
    expect(rows).toHaveLength(5); // header + 4 versions
    expect(rows[1]).toHaveTextContent("v5");
    expect(within(rows[1]).getByText("Discarded")).toHaveAttribute("data-status", "discarded");
    expect(rows[2]).toHaveTextContent("Live");
    expect(rows[2]).toHaveTextContent("owner@example.com");
    expect(rows[2]).toHaveTextContent("tighter citations");
    expect(within(rows[2]).getByText("Eval e3")).toBeInTheDocument();
    expect(rows[3]).toHaveTextContent("import");
    expect(within(rows[3]).getByText("Promoted: eval passed · 0 drops · 1 regressed")).toBeInTheDocument();
    expect(rows[4]).toHaveTextContent("seed");
    // Roll back only on retired rows.
    expect(within(rows[1]).queryByRole("button", { name: /Roll back/ })).not.toBeInTheDocument();
    expect(within(rows[2]).queryByRole("button", { name: /Roll back/ })).not.toBeInTheDocument();
    expect(within(rows[3]).getByRole("button", { name: "Roll back research to v2" })).toBeInTheDocument();
    // And the model's own history.
    expect(await screen.findByRole("region", { name: "History of the research.turn model config" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Roll back research.turn to v0" })).toBeInTheDocument();
  });

  it("rollback asks for confirmation and shows the new live", async () => {
    const rolledBack = serve();
    const user = userEvent.setup();
    renderWithQuery(<HistoryPanels operation="research.turn" />);

    const panel = await promptHistory();
    await user.click(within(panel).getByRole("button", { name: "Roll back research to v2" }));
    expect(rolledBack).toEqual([]);
    expect(within(panel).getByText("Make v2 live again? v3 is retired.")).toBeInTheDocument();
    await user.click(within(panel).getByRole("button", { name: "Confirm roll back research to v2" }));

    expect(await within(panel).findByText("v2 is live now")).toBeInTheDocument();
    expect(rolledBack).toEqual([{ version: 2 }]);
    await waitFor(() => {
      const row = within(panel).getAllByRole("row")[3];
      expect(row).toHaveTextContent("Live");
    });
    expect(within(panel).getByRole("button", { name: "Roll back research to v3" })).toBeInTheDocument();
  });

  it("cancelling the confirmation rolls nothing back", async () => {
    const rolledBack = serve();
    const user = userEvent.setup();
    renderWithQuery(<HistoryPanels operation="research.turn" />);

    const panel = await promptHistory();
    await user.click(within(panel).getByRole("button", { name: "Roll back research to v2" }));
    await user.click(within(panel).getByRole("button", { name: "Cancel" }));
    expect(within(panel).queryByText(/Make v2 live again/)).not.toBeInTheDocument();
    expect(rolledBack).toEqual([]);
  });

  it("an open rollback confirmation does not follow a switch to another operation", async () => {
    serve();
    const other: RegistryOperation = { ...OPERATION, operation: "synthesize", prompts: [], drafts: [] };
    server.use(
      http.get(`${REGISTRY}/operations`, () => HttpResponse.json([OPERATION, other])),
      http.get(`${REGISTRY}/models/synthesize`, () => HttpResponse.json({
        operation: "synthesize", review_only: false, live: modelConfig({ operation: "synthesize" }), draft: null,
        gate: null, history: [modelConfig({ operation: "synthesize" }),
          modelConfig({ id: "s0", operation: "synthesize", version: 0, status: "retired" })],
      })),
    );
    const user = userEvent.setup();
    const { client, rerender } = renderWithQuery(<HistoryPanels operation="research.turn" />);

    const mine = await screen.findByRole("region", { name: "History of the research.turn model config" });
    await user.click(within(mine).getByRole("button", { name: "Roll back research.turn to v0" }));
    expect(within(mine).getByRole("button", { name: "Confirm roll back research.turn to v0" })).toBeInTheDocument();

    rerender(<QueryClientProvider client={client}><HistoryPanels operation="synthesize" /></QueryClientProvider>);
    const theirs = await screen.findByRole("region", { name: "History of the synthesize model config" });
    expect(within(theirs).getByRole("button", { name: "Roll back synthesize to v0" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Confirm roll back/ })).not.toBeInTheDocument();
  });

  it("in prod the draft and eval controls are hidden", async () => {
    serve("prod");
    renderWithQuery(
      <>
        <PromptDrafts operation="research.turn" />
        <ModelDraft operation="research.turn" />
        <EvalPanels operation="research.turn" />
        <HistoryPanels operation="research.turn" />
      </>,
    );

    // The editors are read-only and say where drafting happens.
    await waitFor(() => expect(screen.getAllByText(PROD_NOTE)).toHaveLength(2));
    expect(screen.queryByRole("textbox", { name: "Prompt text" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save model draft" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Discard/ })).not.toBeInTheDocument();
    // History and rollback stay.
    const panel = await promptHistory();
    expect(within(panel).getByRole("button", { name: "Roll back research to v2" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run eval" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByText(/Prompt draft v6/)).not.toBeInTheDocument();
  });
});

describe("HistoryPanel version text", () => {
  it("opens a stored prompt version's text in a side sheet, read only when asked for", async () => {
    serve();
    let asked = 0;
    server.use(http.get(`${REGISTRY}/prompts/research/versions/2`, () => {
      asked += 1;
      return HttpResponse.json(version({ id: "v2", version: 2, status: "retired", text: "You are an analyst. Be brief." }));
    }));
    const user = userEvent.setup();
    renderWithQuery(<HistoryPanel kind="prompt" name="research" />);

    const panel = await promptHistory();
    expect(asked).toBe(0);
    await user.click(within(panel).getByRole("button", { name: "View research v2 text" }));
    const sheet = await screen.findByRole("dialog", { name: "research v2" });
    expect(await within(sheet).findByRole("region", { name: "research v2 text" })).toHaveTextContent("Be brief.");
    await user.click(within(sheet).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("offers no text view on a model config's versions", async () => {
    serve();
    renderWithQuery(<HistoryPanel kind="model" name="research.turn" />);
    const panel = await screen.findByRole("region", { name: "History of the research.turn model config" });
    expect(within(panel).queryByRole("button", { name: /View/ })).not.toBeInTheDocument();
  });
});

describe("HistoryPanel model rollback", () => {
  function serveModel(op: string, retired: Partial<RegistryModelConfig>) {
    const live = modelConfig({ operation: op });
    server.use(
      http.get(`${REGISTRY}/context`, () => HttpResponse.json(context())),
      http.get(`${REGISTRY}/models/${op}`, () => HttpResponse.json({
        operation: op, review_only: false, live, draft: null, gate: null,
        history: [live, modelConfig({ id: "m0", operation: op, version: 0, status: "retired", ...retired })],
      })),
    );
  }

  it("warns what rolling back a re-keying config makes the next run pay for", async () => {
    serveModel("semantic.classify", { model: "gpt-4.1-mini", deployment: "mini", input_usd_per_mtok: 0.4, output_usd_per_mtok: 1.6 });
    const user = userEvent.setup();
    renderWithQuery(<HistoryPanel kind="model" name="semantic.classify" />);

    await user.click(await screen.findByRole("button", { name: "Roll back semantic.classify to v0" }));
    expect(screen.getByText(/Make v0 live again\? v1 is retired\./)).toBeInTheDocument();
    expect(screen.getByText(/re-classifies every document/)).toBeInTheDocument();
  });

  it("warns for an extract.field rollback to another deployment", async () => {
    serveModel("extract.field", { deployment: "gpt41-old" });
    const user = userEvent.setup();
    renderWithQuery(<HistoryPanel kind="model" name="extract.field" />);

    await user.click(await screen.findByRole("button", { name: "Roll back extract.field to v0" }));
    expect(screen.getByText(/re-reads every Field/)).toBeInTheDocument();
  });

  it("does not warn for an extract.field rollback on the same deployment", async () => {
    serveModel("extract.field", { model: "gpt-4.1-mini", temperature: 0.3, input_usd_per_mtok: 0.4, output_usd_per_mtok: 1.6 });
    const user = userEvent.setup();
    renderWithQuery(<HistoryPanel kind="model" name="extract.field" />);

    await user.click(await screen.findByRole("button", { name: "Roll back extract.field to v0" }));
    expect(screen.getByText("Make v0 live again? v1 is retired.")).toBeInTheDocument();
    expect(screen.queryByText(/re-reads every Field/)).not.toBeInTheDocument();
  });

  it("says nothing more for an operation whose stage is not re-keyed", async () => {
    serveModel("research.turn", { model: "gpt-4.1-mini" });
    const user = userEvent.setup();
    renderWithQuery(<HistoryPanel kind="model" name="research.turn" />);

    await user.click(await screen.findByRole("button", { name: "Roll back research.turn to v0" }));
    expect(screen.getByText("Make v0 live again? v1 is retired.")).toBeInTheDocument();
    expect(screen.queryByText(/pays for it again|re-reads every Field/)).not.toBeInTheDocument();
  });
});
