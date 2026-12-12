// Fixtures for the Prompts & models screen (Phase 6). Invented registry
// rows in the shape of the /api/v1/admin/llm-registry responses.

const at = (day, hour = 10) => new Date(Date.UTC(2026, 11, day, hour, 15)).toISOString();

const gate = (over = {}) => ({
  approvable: false, problems: [], eval_needed: true, latest_eval_id: null,
  latest_eval_status: null, passed: false, fresh: null, ...over,
});

const model = (deployment, name, version, input, output) => ({
  deployment, model: name, temperature: 0, version, input_usd_per_mtok: input, output_usd_per_mtok: output,
});

export const operations = [
  {
    operation: "research.turn", eval_kind: "s1", review_only: false,
    prompts: [{ name: "research", version: 7, hash: "9f2c41aa" }],
    model: model("fdi-gpt41", "gpt-4.1", 3, 2, 8),
    drafts: [{
      kind: "prompt", name: "research", version: 8, origin: "screen", note: "Ask for the basis of every figure",
      code_revision: null, created_by: "admin@fdi.example", updated_at: at(11, 16),
      gate: gate({ approvable: true, latest_eval_id: "e-1042", latest_eval_status: "passed", passed: true, fresh: true }),
    }],
  },
  {
    operation: "research.plan", eval_kind: "s1", review_only: false,
    prompts: [{ name: "research", version: 7, hash: "9f2c41aa" }],
    model: model("fdi-gpt41", "gpt-4.1", 2, 2, 8), drafts: [],
  },
  {
    operation: "synthesize", eval_kind: "s1", review_only: false,
    prompts: [{ name: "synthesize", version: 4, hash: "51be7d03" }],
    model: model("fdi-gpt41", "gpt-4.1", 2, 2, 8),
    drafts: [{
      kind: "model", name: "synthesize", version: 3, origin: "screen", note: "Try the mini deployment",
      code_revision: null, created_by: "admin@fdi.example", updated_at: at(10, 9),
      gate: gate({ latest_eval_id: "e-1038", latest_eval_status: "failed", fresh: true, problems: ["the latest eval failed"] }),
    }],
  },
  {
    operation: "extract.field", eval_kind: "fog", review_only: false,
    prompts: [{ name: "extract_field", version: 5, hash: "c07a91e2" }],
    model: model("fdi-gpt41-mini", "gpt-4.1-mini", 4, 0.4, 1.6), drafts: [],
  },
  {
    operation: "fog.mapping", eval_kind: "fog", review_only: false,
    prompts: [{ name: "fog_mapping", version: 3, hash: "aa13f0b9" }],
    model: model("fdi-gpt41", "gpt-4.1", 1, 2, 8),
    drafts: [{
      kind: "prompt", name: "fog_mapping", version: 4, origin: "code", note: null, code_revision: "19b4393",
      created_by: null, updated_at: at(9, 7), gate: gate({ problems: ["the draft has no eval yet"] }),
    }],
  },
  {
    operation: "semantic.classify", eval_kind: null, review_only: true,
    prompts: [{ name: "semantic_classify", version: 2, hash: "4d5e6f70" }],
    model: model("fdi-gpt41-mini", "gpt-4.1-mini", 2, 0.4, 1.6), drafts: [],
  },
  {
    operation: "verify.claim", eval_kind: "s1", review_only: false,
    prompts: [{ name: "verify_claim", version: 6, hash: "be0077c1" }],
    model: model("fdi-gpt41", "gpt-4.1", 2, 2, 8), drafts: [],
  },
];

const LIVE_TEXT = `You are a research analyst working from a company's filed annual reports.

Answer only from the evidence the tools return. For every figure you state:
- give the amount with its unit as printed (for example "₹2,55,324 crore"),
- name the fiscal year and whether it is consolidated or standalone,
- cite the evidence id it came from.

If the filings do not contain the answer, say so plainly. Never estimate a
figure, and never carry a figure over from another company or year.

Plan before you answer: list the facts you need, call the facts tool first,
and fall back to passage search only when a fact is missing.`;

const DRAFT_TEXT = LIVE_TEXT.replace(
  "- name the fiscal year and whether it is consolidated or standalone,",
  "- name the fiscal year (as FY2025-26) and the basis: consolidated or standalone,\n- say when the two bases differ by more than rounding,",
).replace("Never estimate a\nfigure,", "Never estimate or interpolate a\nfigure,");

const DIFF = [
  "--- live v7",
  "+++ draft v8",
  "@@ -3,9 +3,10 @@",
  " Answer only from the evidence the tools return. For every figure you state:",
  " - give the amount with its unit as printed (for example \"₹2,55,324 crore\"),",
  "-- name the fiscal year and whether it is consolidated or standalone,",
  "+- name the fiscal year (as FY2025-26) and the basis: consolidated or standalone,",
  "+- say when the two bases differ by more than rounding,",
  " - cite the evidence id it came from.",
  " ",
  "-If the filings do not contain the answer, say so plainly. Never estimate a",
  "+If the filings do not contain the answer, say so plainly. Never estimate or interpolate a",
  " figure, and never carry a figure over from another company or year.",
].join("\n");

const promptVersion = (over) => ({
  id: `p-${over.version}`, prompt_name: "research", hash: `h${over.version}`, text: null, origin: "screen", note: null,
  code_revision: null, created_by: "u-admin", created_by_email: "admin@fdi.example", created_at: at(1),
  updated_at: at(1), approved_at: null, approved_by: null, approved_by_email: null, eval_run_id: null,
  promotion_evidence: null, ...over,
});

const researchHistory = [
  promptVersion({ version: 8, status: "draft", note: "Ask for the basis of every figure", created_at: at(11, 16), updated_at: at(11, 16), eval_run_id: "e-1042" }),
  promptVersion({ version: 7, status: "live", note: "Plan with the facts tool first", created_at: at(4), approved_at: at(5, 11), approved_by: "u-lead", approved_by_email: "lead@fdi.example", eval_run_id: "e-1017" }),
  promptVersion({ version: 6, status: "discarded", note: "Shorter answer format", created_at: at(2), updated_at: at(3) }),
  promptVersion({ version: 5, status: "retired", note: "Require a citation per figure", created_at: new Date(Date.UTC(2026, 10, 20, 9)).toISOString(), approved_at: new Date(Date.UTC(2026, 10, 21, 14)).toISOString(), approved_by: "u-lead", approved_by_email: "lead@fdi.example", eval_run_id: "e-0961" }),
  promptVersion({ version: 4, status: "retired", origin: "import", note: "Promoted from local", created_at: new Date(Date.UTC(2026, 10, 6, 9)).toISOString(), approved_at: new Date(Date.UTC(2026, 10, 6, 9)).toISOString(), approved_by: "u-admin", approved_by_email: "admin@fdi.example",
    promotion_evidence: { id: "e-0902", verdict: { passed: true, drops: [], regressed_items: [] }, scores: null, versions: { draft: { "prompt:research": 4 } } } }),
  promptVersion({ version: 3, status: "retired", origin: "seed", created_by: null, created_by_email: null, created_at: new Date(Date.UTC(2026, 9, 12, 9)).toISOString() }),
];

const researchPrompt = {
  name: "research", operation: "research.turn", review_only: false,
  live: { ...researchHistory[1], text: LIVE_TEXT },
  draft: { ...researchHistory[0], text: DRAFT_TEXT },
  diff: DIFF, gate: null, history: researchHistory,
};

const modelRow = (over) => ({
  id: `m-${over.version}`, operation: "research.turn", status: "live", deployment: "fdi-gpt41", model: "gpt-4.1",
  temperature: 0, input_usd_per_mtok: 2, output_usd_per_mtok: 8, origin: "screen", note: null, created_by: "u-admin",
  created_by_email: "admin@fdi.example", created_at: at(1), updated_at: at(1), approved_at: null, approved_by: null,
  approved_by_email: null, eval_run_id: null, promotion_evidence: null, ...over,
});

const researchModel = {
  operation: "research.turn", review_only: false, gate: null, draft: null,
  live: modelRow({ version: 3, note: "Move to the gpt-4.1 deployment", approved_at: at(3, 12), approved_by_email: "lead@fdi.example", eval_run_id: "e-1003" }),
  history: [
    modelRow({ version: 3, note: "Move to the gpt-4.1 deployment", approved_at: at(3, 12), approved_by_email: "lead@fdi.example", eval_run_id: "e-1003" }),
    modelRow({ version: 2, status: "retired", deployment: "fdi-gpt4o", model: "gpt-4o", input_usd_per_mtok: 2.5, output_usd_per_mtok: 10, note: "Lower temperature", created_at: new Date(Date.UTC(2026, 10, 14, 9)).toISOString(), approved_at: new Date(Date.UTC(2026, 10, 15, 9)).toISOString(), approved_by_email: "lead@fdi.example" }),
    modelRow({ version: 1, status: "retired", deployment: "fdi-gpt4o", model: "gpt-4o", temperature: 0.2, input_usd_per_mtok: 2.5, output_usd_per_mtok: 10, origin: "seed", created_by_email: null, created_at: new Date(Date.UTC(2026, 9, 12, 9)).toISOString() }),
  ],
};

const evalRun = {
  id: "e-1042", kind: "prompt", draft_row_id: "p-8", operation: "research.turn", status: "passed", include_judge: false,
  plan: {}, versions: null, error: null, estimate_inr: 610, cost_inr: 584.2, report_key: null, created_by: "u-admin",
  created_at: at(11, 16), finished_at: at(11, 17), items_total: 188, items_done: 188,
  verdict: { passed: true, drops: [], regressed_items: [] },
  scores: {
    live: { per_kind: { fact_lookup: { accuracy: 0.92, citation_validity: 0.97, completion_rate: 1 }, comparison: { accuracy: 0.84, citation_validity: 0.95, completion_rate: 0.98 } } },
    draft: { per_kind: { fact_lookup: { accuracy: 0.93, citation_validity: 0.99, completion_rate: 1 }, comparison: { accuracy: 0.86, citation_validity: 0.97, completion_rate: 0.98 } } },
  },
};

export const registryAdminContext = {
  env: "local", is_admin: true, prices_as_of: "2026-12-01", langfuse_url: null,
  known_prices: { "gpt-4.1": [2, 8], "gpt-4.1-mini": [0.4, 1.6], "gpt-4o": [2.5, 10] },
};

const R = "\\/api\\/v1\\/admin\\/llm-registry";
export const routes = [
  ["GET", new RegExp(`^${R}/context$`), registryAdminContext],
  ["GET", new RegExp(`^${R}/operations$`), operations],
  ["GET", new RegExp(`^${R}/prompts/research$`), researchPrompt],
  ["GET", new RegExp(`^${R}/prompts/research/versions/(\\d+)$`), (_u, m) => ({ ...researchHistory.find((v) => String(v.version) === m[1]), text: LIVE_TEXT })],
  ["GET", new RegExp(`^${R}/models/research\\.turn$`), researchModel],
  ["GET", new RegExp(`^${R}/prompt/research/draft/eval/estimate$`), { estimate_inr: 610, remaining_cap_inr: 2390, eval_needed: true, items: 188 }],
  ["GET", new RegExp(`^${R}/evals/e-1042$`), evalRun],
];
