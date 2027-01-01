import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";

import type {
  RegistryDraftSummary, RegistryEvalRun, RegistryGate, RegistryModelConfig, RegistryOperation,
} from "@/lib/api/schema";
import { langfuseTraceUrl, setUnsavedEdits } from "@/lib/llmRegistry";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { EvalPanels, NOT_APPROVABLE } from "./EvalPanel";
import { REKEY } from "./ModelDraft";

const REGISTRY = `${V1}/admin/llm-registry`;

const context = (env: "local" | "prod" = "local", langfuse: string | null = null) => ({
  env, is_admin: true, prices_as_of: "2026-12-01", known_prices: { "gpt-4.1": [2, 8] }, langfuse_url: langfuse,
});

const gate = (over: Partial<RegistryGate> = {}): RegistryGate => ({
  approvable: false, problems: ["the draft has no eval yet"], eval_needed: true,
  latest_eval_id: null, latest_eval_status: null, passed: false, fresh: null, ...over,
});

const draft = (over: Partial<RegistryDraftSummary> = {}): RegistryDraftSummary => ({
  kind: "prompt", name: "research", version: 4, origin: "screen", note: null, code_revision: null,
  created_by: null, updated_at: "2026-12-02T10:00:00Z", gate: gate(), ...over,
});

const operation = (over: Partial<RegistryOperation> = {}): RegistryOperation => ({
  operation: "research.turn", review_only: false, eval_kind: "s1",
  prompts: [{ name: "research", version: 3, hash: "h3" }],
  model: { deployment: "gpt41", model: "gpt-4.1", temperature: 0, input_usd_per_mtok: 2, output_usd_per_mtok: 8, version: 1 },
  drafts: [draft()], ...over,
});

const run = (over: Partial<RegistryEvalRun> = {}): RegistryEvalRun => ({
  id: "e1", kind: "prompt", draft_row_id: "v4", operation: "research.turn", status: "running",
  include_judge: false, plan: {}, versions: null, verdict: null, scores: null, error: null,
  estimate_inr: 12.5, cost_inr: null, report_key: null, created_by: null,
  created_at: "2026-12-02T10:00:00Z", finished_at: null, items_total: 3, items_done: 1, ...over,
});

function serve(ops: RegistryOperation[], opts: { env?: "local" | "prod"; langfuse?: string | null } = {}) {
  server.use(
    http.get(`${REGISTRY}/context`, () => HttpResponse.json(context(opts.env, opts.langfuse ?? null))),
    http.get(`${REGISTRY}/operations`, () => HttpResponse.json(ops)),
  );
}

const estimate = (estimate_inr: number, remaining: number | null) =>
  ({ estimate_inr, remaining_cap_inr: remaining, eval_needed: true, items: 3 });

afterEach(() => setUnsavedEdits("test-editor", false));

describe("langfuseTraceUrl", () => {
  it("joins the UI base and the trace id, or gives null", () => {
    expect(langfuseTraceUrl("http://lf:9516/", "t1")).toBe("http://lf:9516/trace/t1");
    expect(langfuseTraceUrl(null, "t1")).toBeNull();
    expect(langfuseTraceUrl("http://lf:9516", null)).toBeNull();
  });

  it("accepts only an http(s) base", () => {
    expect(langfuseTraceUrl("https://lf.example/", "t1")).toBe("https://lf.example/trace/t1");
    expect(langfuseTraceUrl("javascript:alert(1)//", "t1")).toBeNull();
    expect(langfuseTraceUrl("data:text/html,x", "t1")).toBeNull();
    expect(langfuseTraceUrl("not a url", "t1")).toBeNull();
  });
});

describe("EvalPanels", () => {
  it("starts the eval of a draft that was saved again anew, though no answer came", async () => {
    const keys: (string | null)[] = [];
    serve([operation()]);
    server.use(
      http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`, () => HttpResponse.json(estimate(12.5, 300))),
      http.post(`${REGISTRY}/prompt/research/draft/eval`, ({ request }) => {
        keys.push(request.headers.get("idempotency-key"));
        return HttpResponse.error();
      }),
    );
    const { client } = renderWithQuery(<EvalPanels operation="research.turn" />);
    await screen.findByText("≈ INR 12.50; remaining today INR 300.00");
    const press = async (times: number) => {
      await userEvent.click(await screen.findByRole("button", { name: "Run eval" }));
      await waitFor(() => expect(keys).toHaveLength(times));
    };
    await press(1);
    await press(2);
    expect(keys[1]).toBe(keys[0]);
    serve([operation({ drafts: [draft({ updated_at: "2026-12-02T11:00:00Z" })] })]);
    await client.refetchQueries();
    await press(3);
    expect(keys[2]).not.toBe(keys[0]);
  });

  it("shows estimate, the optional judge checkbox and progress", async () => {
    let ops = [operation()];
    const judged: string[] = [];
    let started: unknown = null;
    let polls = 0;
    server.use(
      http.get(`${REGISTRY}/context`, () => HttpResponse.json(context())),
      http.get(`${REGISTRY}/operations`, () => HttpResponse.json(ops)),
      http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`, ({ request }) => {
        const judge = new URL(request.url).searchParams.get("include_judge");
        judged.push(judge ?? "");
        return HttpResponse.json(judge === "true" ? estimate(40, 300) : estimate(12.5, 300));
      }),
      http.post(`${REGISTRY}/prompt/research/draft/eval`, async ({ request }) => {
        started = await request.json();
        ops = [operation({ drafts: [draft({ gate: gate({ latest_eval_id: "e1", latest_eval_status: "queued" }) })] })];
        return HttpResponse.json({ eval_id: "e1", estimate_inr: 40 }, { status: 202 });
      }),
      http.get(`${REGISTRY}/evals/e1`, () => {
        polls += 1;
        if (polls === 1) return HttpResponse.json(run({ include_judge: true }));
        ops = [operation({ drafts: [draft({ gate: gate({ latest_eval_id: "e1", latest_eval_status: "passed",
          passed: true, fresh: true, approvable: true, problems: [] }) })] })];
        return HttpResponse.json(run({ include_judge: true, status: "passed", items_done: 3, cost_inr: 38.2,
          verdict: { passed: true, drops: [], regressed_items: [] } }));
      }),
    );
    const user = userEvent.setup();
    renderWithQuery(<EvalPanels operation="research.turn" pollMs={30} />);

    expect(await screen.findByText("≈ INR 12.50; remaining today INR 300.00")).toBeInTheDocument();
    const judge = screen.getByRole("checkbox", { name: "Include LLM judge (scores shown only, never gates)" });
    expect(judge).not.toBeChecked();
    await user.click(judge);
    expect(await screen.findByText("≈ INR 40.00; remaining today INR 300.00")).toBeInTheDocument();
    expect(judged).toContain("true");

    await user.click(screen.getByRole("button", { name: "Run eval" }));
    expect(started).toEqual({ include_judge: true });
    expect(await screen.findByText("1/3 items")).toBeInTheDocument();
    // Polled until it finished.
    expect(await screen.findByText(/Passed: no regression against live/)).toBeInTheDocument();
    expect(screen.getByText("3/3 items")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled());
  });

  it("disables Run eval when the estimate is over what is left of the cap", async () => {
    serve([operation()]);
    server.use(http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`,
      () => HttpResponse.json(estimate(50, 20))));
    renderWithQuery(<EvalPanels operation="research.turn" />);

    expect(await screen.findByText("≈ INR 50.00; remaining today INR 20.00")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run eval" })).toBeDisabled();
    expect(screen.getByText("The estimate is more than what is left of today's spend cap.")).toBeInTheDocument();
  });

  it("lists regressed items with Langfuse links", async () => {
    serve([operation({ drafts: [draft({ gate: gate({ latest_eval_id: "e1", latest_eval_status: "failed",
      problems: ["the latest eval failed"] }) })] })], { langfuse: "http://lf:9516/" });
    server.use(
      http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`, () => HttpResponse.json(estimate(12.5, null))),
      http.get(`${REGISTRY}/evals/e1`, () => HttpResponse.json(run({
        status: "failed", items_done: 3, cost_inr: 11,
        verdict: { passed: false, drops: ["fact_lookup.accuracy 0.90→0.80"], regressed_items: ["q1", "q2"] },
        scores: {
          live: { per_kind: { fact_lookup: { accuracy: 0.9, citation_validity: 1, completion_rate: 1 } } },
          draft: { per_kind: { fact_lookup: { accuracy: 0.8, citation_validity: 1, completion_rate: 1 } } },
          trace_ids: { q1: { live: "tl1", draft: "td1" } },
        },
      }))),
    );
    renderWithQuery(<EvalPanels operation="research.turn" />);

    expect(await screen.findByText(/Failed: regressed against live/)).toBeInTheDocument();
    expect(screen.getByText("fact_lookup.accuracy 0.90→0.80")).toBeInTheDocument();
    const regressed = screen.getByRole("list", { name: "Regressed items" });
    expect(within(regressed).getByRole("link", { name: "q1 (draft trace)" }))
      .toHaveAttribute("href", "http://lf:9516/trace/td1");
    expect(within(regressed).getByRole("link", { name: "live trace" }))
      .toHaveAttribute("href", "http://lf:9516/trace/tl1");
    // No trace id: plain text.
    expect(within(regressed).getByText("q2")).toBeInTheDocument();
    expect(within(regressed).queryByRole("link", { name: /q2/ })).not.toBeInTheDocument();
    expect(screen.getByText("≈ INR 12.50; remaining today: no cap")).toBeInTheDocument();
    // The comparison table: live → draft per kind.
    expect(screen.getByRole("table", { name: "Scores, live → draft" })).toHaveTextContent("0.90 → 0.80");
  });

  it("shows plain regressed items when Langfuse is off", async () => {
    serve([operation({ drafts: [draft({ gate: gate({ latest_eval_id: "e1", latest_eval_status: "failed" }) })] })]);
    server.use(
      http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`, () => HttpResponse.json(estimate(1, null))),
      http.get(`${REGISTRY}/evals/e1`, () => HttpResponse.json(run({ status: "failed", items_done: 3,
        verdict: { passed: false, drops: [], regressed_items: ["q1"] },
        scores: { trace_ids: { q1: { live: "tl1", draft: "td1" } } } }))),
    );
    renderWithQuery(<EvalPanels operation="research.turn" />);

    const regressed = await screen.findByRole("list", { name: "Regressed items" });
    expect(within(regressed).getByText("q1")).toBeInTheDocument();
    expect(within(regressed).queryByRole("link")).not.toBeInTheDocument();
  });

  it("Approve is disabled unless the latest eval passed and is fresh", async () => {
    serve([operation({ drafts: [draft({ gate: gate({ latest_eval_id: "e1", latest_eval_status: "passed",
      passed: true, fresh: false, problems: ["live moved since the eval: run a fresh eval"] }) })] })]);
    server.use(
      http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`, () => HttpResponse.json(estimate(1, null))),
      http.get(`${REGISTRY}/evals/e1`, () => HttpResponse.json(run({ status: "passed", items_done: 3,
        verdict: { passed: true, drops: [], regressed_items: [] } }))),
    );
    renderWithQuery(<EvalPanels operation="research.turn" />);

    expect(await screen.findByText("live moved since the eval: run a fresh eval")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
  });

  it("says why when the gate is not approvable but gives no problem", async () => {
    serve([operation({ drafts: [draft({ gate: gate({ problems: [] }) })] })]);
    server.use(http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`, () => HttpResponse.json(estimate(1, null))));
    renderWithQuery(<EvalPanels operation="research.turn" />);

    expect(await screen.findByText(NOT_APPROVABLE)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
  });

  it("disables Approve while an eval of the draft is running", async () => {
    serve([operation({ drafts: [draft({ gate: gate({ latest_eval_id: "e1", latest_eval_status: "running",
      approvable: true, problems: [] }) })] })]);
    server.use(
      http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`, () => HttpResponse.json(estimate(1, null))),
      http.get(`${REGISTRY}/evals/e1`, () => HttpResponse.json(run())),
    );
    renderWithQuery(<EvalPanels operation="research.turn" pollMs={60_000} />);

    expect(await screen.findByText("1/3 items")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
  });

  it("shows the gate's newer eval over the one this panel started", async () => {
    let ops = [operation()];
    server.use(
      http.get(`${REGISTRY}/context`, () => HttpResponse.json(context())),
      http.get(`${REGISTRY}/operations`, () => HttpResponse.json(ops)),
      http.get(`${REGISTRY}/prompt/research/draft/eval/estimate`, () => HttpResponse.json(estimate(1, null))),
      http.post(`${REGISTRY}/prompt/research/draft/eval`, () => {
        // Another admin's eval of the same draft lands after ours.
        ops = [operation({ drafts: [draft({ gate: gate({ latest_eval_id: "e2", latest_eval_status: "running" }) })] })];
        return HttpResponse.json({ eval_id: "e1", estimate_inr: 1 }, { status: 202 });
      }),
      http.get(`${REGISTRY}/evals/e1`, () => HttpResponse.json(run({ items_done: 1 }))),
      http.get(`${REGISTRY}/evals/e2`, () => HttpResponse.json(run({ id: "e2", items_done: 2 }))),
    );
    const user = userEvent.setup();
    renderWithQuery(<EvalPanels operation="research.turn" pollMs={60_000} />);

    await user.click(await screen.findByRole("button", { name: "Run eval" }));
    expect(await screen.findByText("2/3 items")).toBeInTheDocument();
    expect(screen.queryByText("1/3 items")).not.toBeInTheDocument();
  });

  it("enables Approve for a review-only operation, labelled Review only, with no eval controls", async () => {
    const reviewOnly = operation({
      operation: "semantic.classify", review_only: true, eval_kind: null,
      prompts: [{ name: "semantic_classify", version: 0, hash: "h0" }],
      drafts: [draft({ name: "semantic_classify", version: 1,
        gate: gate({ eval_needed: false, approvable: true, problems: [] }) })],
    });
    serve([reviewOnly]);
    let approved: unknown = null;
    server.use(http.post(`${REGISTRY}/prompt/semantic_classify/draft/approve`, async ({ request }) => {
      approved = await request.json();
      return HttpResponse.json({ kind: "prompt", name: "semantic_classify", version: 1, status: "live" });
    }));
    const user = userEvent.setup();
    renderWithQuery(<EvalPanels operation="semantic.classify" />);

    const approve = await screen.findByRole("button", { name: "Approve" });
    expect(approve).toBeEnabled();
    expect(screen.getAllByText("Review only").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Run eval" })).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();

    await user.type(screen.getByRole("textbox", { name: "Approval note" }), "reads fine");
    await user.click(approve);
    expect(approved).toEqual({ note: "reads fine" });
    expect(await screen.findByText("Prompt semantic_classify v1 is live")).toBeInTheDocument();
  });

  it("disables Approve while an editor holds unsaved edits", async () => {
    serve([operation({ drafts: [draft({ gate: gate({ eval_needed: false, approvable: true, problems: [] }) })],
      review_only: true })]);
    renderWithQuery(<EvalPanels operation="research.turn" />);

    const approve = await screen.findByRole("button", { name: "Approve" });
    expect(approve).toBeEnabled();
    setUnsavedEdits("test-editor", true);
    await waitFor(() => expect(approve).toBeDisabled());
    expect(screen.getByText("Save or discard your edits before approving.")).toBeInTheDocument();
    setUnsavedEdits("test-editor", false);
    await waitFor(() => expect(approve).toBeEnabled());
  });

  it("shows a 409 refusal inline and reads the gate again", async () => {
    let reads = 0;
    server.use(
      http.get(`${REGISTRY}/context`, () => HttpResponse.json(context())),
      http.get(`${REGISTRY}/operations`, () => {
        reads += 1;
        return HttpResponse.json([operation({ review_only: true,
          drafts: [draft({ gate: gate({ eval_needed: false, approvable: true, problems: [] }) })] })]);
      }),
      http.post(`${REGISTRY}/prompt/research/draft/approve`, () =>
        HttpResponse.json({ detail: "live moved under the approval: try again" }, { status: 409 })),
    );
    const user = userEvent.setup();
    renderWithQuery(<EvalPanels operation="research.turn" />);

    await user.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByText("live moved under the approval: try again")).toBeInTheDocument();
    await waitFor(() => expect(reads).toBeGreaterThan(1));
  });

  it("warns before approving a model draft that re-keys a stage", async () => {
    const live: RegistryModelConfig = {
      id: "m1", operation: "extract.field", version: 1, status: "live", deployment: "gpt41", model: "gpt-4.1",
      temperature: 0, input_usd_per_mtok: 2, output_usd_per_mtok: 8, origin: "seed", note: null,
      created_by: null, created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:00:00Z",
      approved_at: null, approved_by: null, eval_run_id: null,
    };
    const modelDraft = { ...live, id: "m2", version: 2, status: "draft", model: "gpt-4.1-mini", deployment: "mini" };
    serve([operation({ operation: "extract.field", review_only: true, eval_kind: null, prompts: [],
      drafts: [draft({ kind: "model", name: "extract.field", version: 2,
        gate: gate({ eval_needed: false, approvable: true, problems: [] }) })] })]);
    server.use(http.get(`${REGISTRY}/models/extract.field`, () => HttpResponse.json({
      operation: "extract.field", review_only: true, live, draft: modelDraft, gate: null, history: [modelDraft, live],
    })));
    renderWithQuery(<EvalPanels operation="extract.field" />);

    expect(await screen.findByText(REKEY["extract.field"])).toBeInTheDocument();
  });
});
