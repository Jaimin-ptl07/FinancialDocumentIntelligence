// Fixture data for the Research screens (scripts/shots/run.mjs). Invented
// figures in the shape of the real API; nothing here is read by the app.

const NOW = Date.now();
const ago = (hours) => new Date(NOW - hours * 3_600_000).toISOString();
const at = (seconds) => new Date(NOW - 2 * 3_600_000 + seconds * 1000).toISOString();

const COMPANIES = {
  "c-tcs": "Tata Consultancy Services Limited",
  "c-infy": "Infosys Limited",
  "c-airtel": "Bharti Airtel Limited",
  "c-ril": "Reliance Industries Limited",
};

// ------------------------------------------------------------ conversations

const conversation = (id, title, company_ids, hours, messages = 2) => ({
  conversation_id: id,
  title,
  company_id: company_ids.length === 1 ? company_ids[0] : null,
  company_ids,
  messages,
  created_at: ago(hours + 0.2),
  updated_at: ago(hours),
});

export const conversations = [
  conversation("v-margin", "How has TCS's operating margin moved over three years?", ["c-tcs"], 0.4, 2),
  conversation("v-running", "What were Bharti Airtel's total borrowings and finance costs in FY2024-25, and how did they change?", ["c-airtel"], 1.5, 1),
  conversation("v-compare", "Compare revenue from operations for TCS and Infosys, FY2024-25 and FY2025-26", ["c-tcs", "c-infy"], 5, 2),
  conversation("v-failed", "Reliance segment revenue: retail and digital services", ["c-ril"], 30, 1),
  conversation("v-hdfc", "Which companies report a net interest margin, and on which page?", [], 52, 4),
  conversation("v-lt", "Larsen & Toubro order book by segment at the end of FY2024-25, with the share from international orders", ["c-lt"], 24 * 4, 6),
  conversation("v-old-1", "Infosys headcount and attrition", ["c-infy"], 24 * 12, 2),
  conversation("v-old-2", "Did TCS change its dividend policy?", ["c-tcs"], 24 * 31, 4),
];

// ------------------------------------------------------------------ answers

const claim = (id, text, over = {}) => ({
  claim_id: id,
  text,
  kind: "figure",
  evidence_ids: [`ev-${id}`],
  company_id: "c-tcs",
  concept: null,
  metric: null,
  fiscal_year: "FY2025-26",
  basis: "consolidated",
  value: null,
  unit: null,
  status: "verified",
  checks: [
    { check: "evidence_exists", passed: true, detail: "" },
    { check: "company", passed: true, detail: "" },
    { check: "fiscal_year", passed: true, detail: "" },
    { check: "basis", passed: true, detail: "" },
    { check: "unit", passed: true, detail: "" },
    { check: "value", passed: true, detail: "Matches the cell as printed." },
    { check: "reconciliation", passed: null, detail: "" },
  ],
  reason: null,
  task_id: null,
  ...over,
});

// A row of the statement on the fixture PDF page, in inches from the top-left.
const region = (page, row) => {
  const top = (176 + row * 22) / 72;
  return [{ page_number: page, polygon: [4.9, top, 6.05, top, 6.05, top + 0.24, 4.9, top + 0.24] }];
};

const citation = (n, claimId, over = {}) => ({
  evidence_id: `ev-${claimId}`,
  kind: "fact",
  claims: [n],
  doc_id: "d-tcs-26",
  doc_key: "TCS-Annual-Report-2025-26.pdf",
  version: 1,
  company_id: "c-tcs",
  fiscal_year: "FY2025-26",
  page: 84,
  section: "Consolidated Statement of Profit and Loss",
  basis: "consolidated",
  table_index: 3,
  row_label: null,
  column_header: null,
  chunk_id: null,
  bounding_regions: region(84, 0),
  ...over,
});

const message = (over) => ({
  message_id: "m",
  seq: 1,
  role: "user",
  kind: "question",
  text: "",
  run_id: null,
  run_status: null,
  claims: [],
  not_verified: [],
  citations: [],
  scope: null,
  created_at: ago(1),
  ...over,
});

// --- v-margin: a finished answer with chips, verified claims and a "could not verify" section.

const marginClaims = [
  claim("m1", "TCS's operating margin was 24.6% in FY2023-24", { metric: "operating_margin", fiscal_year: "FY2023-24", value: "24.6", unit: "%" }),
  claim("m2", "TCS's operating margin was 24.3% in FY2024-25", { metric: "operating_margin", fiscal_year: "FY2024-25", value: "24.3", unit: "%" }),
  claim("m3", "TCS's operating margin was 24.5% in FY2025-26", { metric: "operating_margin", value: "24.5", unit: "%" }),
  claim("m4", "TCS's revenue from operations was ₹2,67,021 crore in FY2025-26", { concept: "RFOGRS", value: "2,67,021", unit: "crore" }),
  claim("m5", "The FY2024-25 margin was held back by wage increases effective April 2024 and third-party costs on a large public-sector deal", {
    kind: "qualitative",
    fiscal_year: "FY2024-25",
    checks: [
      { check: "evidence_exists", passed: true, detail: "" },
      { check: "qualitative_support", passed: true, detail: "The passage states both reasons." },
    ],
  }),
  claim("m6", "Attrition fell to 12.1% in FY2025-26", { status: "unsupported", value: "12.1", unit: "%", reason: "The cited passage gives attrition for IT services only; no Evidence states a company-wide figure." }),
  claim("m7", "The operating margin is expected to reach 26% next year", { status: "inconclusive", kind: "qualitative", reason: "The Report gives an aspirational band of 26 to 28%, not a forecast for next year." }),
];

const marginAnswer = message({
  message_id: "v-margin-a",
  seq: 2,
  role: "assistant",
  kind: "answer",
  run_id: "r-margin",
  text: [
    "TCS's operating margin has stayed in a narrow band. It was 24.6% [1] in FY2023-24, eased to 24.3% [2] in FY2024-25 and recovered to 24.5% [3] in FY2025-26, on revenue from operations of ₹2,67,021 crore [4].",
    "",
    "The FY2024-25 dip followed wage increases effective April 2024 and higher third-party costs on a large public-sector deal [5].",
  ].join("\n"),
  claims: marginClaims,
  citations: [
    citation(1, "m1", { doc_id: "d-tcs-24", doc_key: "TCS-Annual-Report-2023-24.pdf", fiscal_year: "FY2023-24", page: 31, section: "Management Discussion and Analysis", table_index: 1, row_label: "Operating margin", column_header: "FY2023-24", bounding_regions: region(31, 3) }),
    citation(2, "m2", { doc_id: "d-tcs-25", doc_key: "TCS-Annual-Report-2024-25.pdf", fiscal_year: "FY2024-25", page: 33, section: "Management Discussion and Analysis", table_index: 1, row_label: "Operating margin", column_header: "FY2024-25", bounding_regions: region(33, 3) }),
    citation(3, "m3", { page: 34, section: "Management Discussion and Analysis", table_index: 1, row_label: "Operating margin", column_header: "FY2025-26", bounding_regions: region(34, 3) }),
    citation(4, "m4", { row_label: "Revenue from operations", column_header: "FY2025-26" }),
    citation(5, "m5", { kind: "passage", doc_id: "d-tcs-25", doc_key: "TCS-Annual-Report-2024-25.pdf", fiscal_year: "FY2024-25", page: 36, section: "Management Discussion and Analysis", table_index: null, chunk_id: "ch-36-2", bounding_regions: region(36, 5) }),
  ],
  not_verified: [
    { claim_id: "m6", text: marginClaims[5].text, status: "unsupported", reason: marginClaims[5].reason },
    { claim_id: "m7", text: marginClaims[6].text, status: "inconclusive", reason: marginClaims[6].reason },
  ],
  created_at: ago(0.4),
});

// --- v-compare: comparable figures across two Companies and two Fiscal years.

const compareClaims = [
  claim("c1", "TCS's revenue from operations was ₹2,55,324 crore in FY2024-25", { concept: "RFOGRS", fiscal_year: "FY2024-25", value: "2,55,324", unit: "crore" }),
  claim("c2", "TCS's revenue from operations was ₹2,67,021 crore in FY2025-26", { concept: "RFOGRS", value: "2,67,021", unit: "crore" }),
  claim("c3", "Infosys's revenue from operations was ₹1,62,990 crore in FY2024-25", { concept: "RFOGRS", company_id: "c-infy", fiscal_year: "FY2024-25", value: "1,62,990", unit: "crore" }),
  claim("c4", "Infosys's revenue from operations was ₹1,71,465 crore in FY2025-26", { concept: "RFOGRS", company_id: "c-infy", value: "1,71,465", unit: "crore" }),
  claim("c5", "TCS's revenue from operations grew 4.6% in FY2025-26", { metric: "revenue_growth", value: "4.6", unit: "%" }),
  claim("c6", "Infosys's revenue from operations grew 5.2% in FY2025-26", { metric: "revenue_growth", company_id: "c-infy", value: "5.2", unit: "%" }),
];

const infy = { doc_id: "d-infy-26", doc_key: "Infosys-Integrated-Annual-Report-2025-26.pdf", company_id: "c-infy", page: 212, table_index: 2 };

const compareAnswer = message({
  message_id: "v-compare-a",
  seq: 2,
  role: "assistant",
  kind: "answer",
  run_id: "r-compare",
  text: [
    "Infosys grew slightly faster than TCS in FY2025-26, from a smaller base.",
    "",
    "- TCS's consolidated revenue from operations rose from ₹2,55,324 crore [1] to ₹2,67,021 crore [2], growth of 4.6% [5].",
    "- Infosys's rose from ₹1,62,990 crore [3] to ₹1,71,465 crore [4], growth of 5.2% [6].",
  ].join("\n"),
  claims: compareClaims,
  citations: [
    citation(1, "c1", { fiscal_year: "FY2024-25", row_label: "Revenue from operations", column_header: "FY2024-25", bounding_regions: region(84, 0) }),
    citation(2, "c2", { row_label: "Revenue from operations", column_header: "FY2025-26" }),
    citation(3, "c3", { ...infy, fiscal_year: "FY2024-25", row_label: "Revenue from operations", column_header: "FY2024-25", bounding_regions: region(212, 0) }),
    citation(4, "c4", { ...infy, row_label: "Revenue from operations", column_header: "FY2025-26", bounding_regions: region(212, 0) }),
    citation(5, "c5", { kind: "calculation", row_label: "Revenue from operations", column_header: "FY2025-26" }),
    citation(6, "c6", { ...infy, kind: "calculation", row_label: "Revenue from operations", column_header: "FY2025-26", bounding_regions: region(212, 0) }),
  ],
  created_at: ago(5),
});

const threads = {
  "v-margin": [
    message({ message_id: "v-margin-q", text: "How has TCS's operating margin moved over three years?", run_id: "r-margin", run_status: "completed", created_at: ago(0.5) }),
    marginAnswer,
  ],
  "v-compare": [
    message({ message_id: "v-compare-q", text: "Compare revenue from operations for TCS and Infosys, FY2024-25 and FY2025-26", run_id: "r-compare", run_status: "completed", created_at: ago(5.1) }),
    compareAnswer,
  ],
  "v-running": [
    message({ message_id: "v-running-q", text: "What were Bharti Airtel's total borrowings and finance costs in FY2024-25, and how did they change from the year before?", run_id: "r-running", run_status: "running", created_at: ago(0.01) }),
  ],
  "v-failed": [
    message({ message_id: "v-failed-q", text: "What was Reliance's revenue from the retail and digital services segments in FY2025-26?", run_id: "r-failed", run_status: "failed", created_at: ago(30) }),
    message({ message_id: "v-failed-a", seq: 2, role: "assistant", kind: "failure", run_id: "r-failed", text: "The run failed before an answer was verified, so nothing is shown as an answer.", created_at: ago(29.9) }),
  ],
};

// ------------------------------------------------------------------- events

const event = (run, seq, type, payload = {}) => ({ id: `${run}:${seq}`, run_id: run, seq, type, payload, created_at: at(seq * 3) });
const tool = (task, call, name, args, agent) => ({ tool: name, step: 1000 + call, call_id: `call-${call}`, task_id: task, args, agent });
const done = (base, ms, evidence, preview) => ({ ...base, ok: true, duration_ms: ms, evidence, preview });

const marginPlan = {
  tasks: 3,
  specialists: ["research", "analytics", "verification"],
  task_keys: ["t1", "t2", "t3"],
  task_specialists: ["research", "analytics", "verification"],
  task_titles: ["Find revenue and operating profit for FY2023-24 to FY2025-26", "Calculate the operating margin for each year", "Check each figure against its source"],
};

const marginEvents = (() => {
  const r = "r-margin";
  const search = tool("a", 1, "search_financial_tables", "company=TCS, query=revenue from operations, operating profit", "research");
  const fact = tool("a", 2, "get_financial_fact", "concept=RFOGRS, fiscal_years=FY2023-24..FY2025-26, basis=consolidated", "research");
  const metric = tool("b", 3, "calculate_metric", "metric=operating_margin, fiscal_years=FY2023-24..FY2025-26", "analytics");
  const inspect = tool("c", 4, "inspect_evidence", "evidence=5", "verification");
  return [
    event(r, 1, "run.queued"),
    event(r, 2, "run.started"),
    event(r, 3, "plan.created", marginPlan),
    event(r, 4, "task.started", { task_id: "a", specialist: "research", agent: "research", title: marginPlan.task_titles[0], key: "t1" }),
    event(r, 5, "tool.started", search),
    event(r, 6, "tool.completed", done(search, 2300, 6, "results: 6 tables; best match: Consolidated Statement of Profit and Loss, page 84")),
    event(r, 7, "tool.started", fact),
    event(r, 8, "tool.completed", done(fact, 410, 3, "FY2023-24: 240893; FY2024-25: 255324; FY2025-26: 267021 (crore)")),
    event(r, 9, "task.completed", { task_id: "a", status: "completed" }),
    event(r, 10, "task.started", { task_id: "b", specialist: "analytics", agent: "analytics", title: marginPlan.task_titles[1], key: "t2" }),
    event(r, 11, "tool.started", metric),
    event(r, 12, "tool.completed", done(metric, 180, 3, "FY2023-24: 24.6%; FY2024-25: 24.3%; FY2025-26: 24.5%")),
    event(r, 13, "task.completed", { task_id: "b", status: "completed" }),
    event(r, 14, "task.started", { task_id: "c", specialist: "verification", agent: "verification", title: marginPlan.task_titles[2], key: "t3" }),
    event(r, 15, "tool.started", inspect),
    event(r, 16, "tool.completed", done(inspect, 900, 5, "5 of 7 claims verified; 1 unsupported; 1 inconclusive")),
    event(r, 17, "task.completed", { task_id: "c", status: "completed" }),
    event(r, 18, "answer.completed", { message_id: marginAnswer.message_id, kind: "answer", verified: 5, message: marginAnswer }),
    event(r, 19, "run.completed", { status: "completed" }),
  ];
})();

const compareEvents = (() => {
  const r = "r-compare";
  const compare = tool("a", 1, "compare_concept_across_reports", "concept=RFOGRS, companies=TCS, Infosys, fiscal_years=FY2024-25, FY2025-26", "comparison");
  return [
    event(r, 1, "run.started"),
    event(r, 2, "plan.created", { tasks: 1, specialists: ["comparison"], task_keys: ["t1"], task_specialists: ["comparison"], task_titles: ["Compare revenue from operations across both companies"] }),
    event(r, 3, "task.started", { task_id: "a", specialist: "comparison", agent: "comparison", title: "Compare revenue from operations across both companies", key: "t1" }),
    event(r, 4, "tool.started", compare),
    event(r, 5, "tool.completed", done(compare, 1700, 4, "comparable: true; 4 values")),
    event(r, 6, "task.completed", { task_id: "a", status: "completed" }),
    event(r, 7, "answer.completed", { message_id: compareAnswer.message_id, kind: "answer", verified: 6, message: compareAnswer }),
    event(r, 9, "run.completed", { status: "completed" }),
  ];
})();

// A run caught in the middle: the plan is made, one task is done, the second is working.
const runningEvents = (() => {
  const r = "r-running";
  const now = (seq) => ({ ...event(r, seq, ""), created_at: new Date(Date.now() - (40 - seq * 3) * 1000).toISOString() });
  const e = (seq, type, payload = {}) => ({ ...now(seq), type, payload });
  const titles = ["Find total borrowings in the FY2024-25 and FY2023-24 balance sheets", "Find finance costs in the statement of profit and loss", "Calculate the year-on-year change", "Check each figure against its source"];
  const search = tool("a", 1, "search_financial_tables", "company=Bharti Airtel, query=borrowings current non-current", "research");
  const read = tool("a", 2, "get_table_details", "report=Airtel-Integrated-Report-2024-25.pdf, page=231, table=2", "research");
  const costs = tool("b", 3, "search_financial_tables", "company=Bharti Airtel, query=finance costs", "research");
  return [
    e(1, "run.queued"),
    e(2, "run.started"),
    e(3, "plan.created", { tasks: 4, specialists: ["research", "analytics", "verification"], task_keys: ["t1", "t2", "t3", "t4"], task_specialists: ["research", "research", "analytics", "verification"], task_titles: titles }),
    e(4, "task.started", { task_id: "a", specialist: "research", agent: "research", title: titles[0], key: "t1" }),
    e(5, "tool.started", search),
    e(6, "tool.completed", done(search, 2100, 4, "results: 4 tables; best match: Consolidated Balance Sheet, page 231")),
    e(7, "tool.started", read),
    e(8, "tool.completed", done(read, 640, 2, "Borrowings (non-current): 1,52,480; Borrowings (current): 31,265 (crore)")),
    e(9, "task.completed", { task_id: "a", status: "completed" }),
    e(10, "task.started", { task_id: "b", specialist: "research", agent: "research", title: titles[1], key: "t2" }),
    e(11, "tool.started", costs),
  ];
})();

const failedEvents = (() => {
  const r = "r-failed";
  const search = tool("a", 1, "search_document_sections", "company=Reliance Industries, query=segment revenue retail digital services", "research");
  return [
    event(r, 1, "run.started"),
    event(r, 2, "plan.created", { tasks: 2, specialists: ["research", "verification"], task_keys: ["t1", "t2"], task_specialists: ["research", "verification"], task_titles: ["Find segment revenue in the FY2025-26 segment note", "Check each figure against its source"] }),
    event(r, 3, "task.started", { task_id: "a", specialist: "research", agent: "research", title: "Find segment revenue in the FY2025-26 segment note", key: "t1" }),
    event(r, 4, "tool.started", search),
    event(r, 5, "tool.completed", { ...search, ok: false, duration_ms: 120000, evidence: 0, preview: null }),
    event(r, 6, "run.failed", { error: "The language model did not respond within 120 seconds (upstream timeout). The run was stopped at its last checkpoint; resuming continues from there." }),
  ];
})();

const feeds = { "v-margin": marginEvents, "v-compare": compareEvents, "v-running": runningEvents, "v-failed": failedEvents };

const sse = (events, { open = false } = {}) =>
  // An unfinished feed asks the client to wait before it reconnects.
  (open ? "retry: 600000\n\n" : "") + events.map((e) => `id: ${e.id}\nevent: ${e.type}\ndata: ${JSON.stringify(e)}\n\n`).join("");

// ----------------------------------------------------------------- evidence

const evidenceBody = (id) => {
  const claimId = id.replace(/^ev-/, "");
  const cited = [...marginAnswer.citations, ...compareAnswer.citations].find((c) => c.evidence_id === id);
  const c = [...marginClaims, ...compareClaims].find((x) => x.claim_id === claimId);
  const content = {
    m4: "Revenue from operations    2,67,021    2,55,324\nOther income    4,402    3,964\nTotal income    2,71,423    2,59,288",
    c1: "Revenue from operations    2,67,021    2,55,324\nOther income    4,402    3,964\nTotal income    2,71,423    2,59,288",
    c2: "Revenue from operations    2,67,021    2,55,324\nOther income    4,402    3,964\nTotal income    2,71,423    2,59,288",
    c3: "Revenue from operations    1,71,465    1,62,990\nOther income, net    3,600    3,210",
    c4: "Revenue from operations    1,71,465    1,62,990\nOther income, net    3,600    3,210",
    m5: "Operating margin for the year was 24.3%, lower by 30 basis points. The decline reflects wage increases effective April 2024 and higher third-party costs on a large public-sector deal, partly offset by productivity and currency.",
  }[claimId] ?? `Operating margin (%)    ${c?.value ?? ""}`;
  return {
    evidence: {
      evidence_id: id,
      kind: cited?.kind ?? "fact",
      doc_id: cited?.doc_id ?? "d-tcs-26",
      doc_key: cited?.doc_key ?? "TCS-Annual-Report-2025-26.pdf",
      version: 1,
      company_id: cited?.company_id ?? "c-tcs",
      fiscal_year: cited?.fiscal_year ?? "FY2025-26",
      page: cited?.page ?? 84,
      section: cited?.section ?? "Consolidated Statement of Profit and Loss",
      section_type: null,
      basis: "consolidated",
      content,
      table_index: cited?.table_index ?? null,
      cell_refs: [],
      links: [],
      bounding_regions: cited?.bounding_regions ?? [],
      value: null,
      retrieval_path: null,
      retrieval_paths: [],
      score: null,
    },
    context: {},
  };
};

// A small real PDF: 240 pages that all draw one statement, so any cited page
// number can be shown with its region ringed.
function statementPdf() {
  const rows = [
    ["Revenue from operations", "2,67,021", "2,55,324"],
    ["Other income", "4,402", "3,964"],
    ["Total income", "2,71,423", "2,59,288"],
    ["Operating margin (%)", "24.5", "24.3"],
    ["Employee benefit expenses", "1,52,117", "1,45,788"],
    ["Cost of equipment and software licences", "9,870", "8,510"],
    ["Finance costs", "812", "796"],
    ["Depreciation and amortisation expense", "5,480", "5,242"],
    ["Other expenses", "34,930", "33,100"],
    ["Profit before tax", "68,214", "65,852"],
    ["Tax expense", "17,340", "16,534"],
    ["Profit for the year", "50,874", "49,318"],
  ];
  const text = (x, y, size, s, font = "F1") => `BT /${font} ${size} Tf ${x} ${y} Td (${s.replace(/[()\\]/g, "\\$&")}) Tj ET\n`;
  let stream = text(56, 770, 14, "Consolidated Statement of Profit and Loss", "F2");
  stream += text(56, 752, 9, "for the year ended March 31, 2026    (Rs. in crore)");
  stream += text(56, 690, 9, "Particulars", "F2") + text(356, 690, 9, "Year ended Mar 31, 2026", "F2") + text(466, 690, 9, "Mar 31, 2025", "F2");
  stream += "0.6 w 56 682 m 540 682 l S\n";
  rows.forEach(([label, a, b], i) => {
    const y = 842 - 176 - i * 22 - 13;
    const bold = /^(Total|Profit)/.test(label) ? "F2" : "F1";
    stream += text(56, y, 10, label, bold) + text(376, y, 10, a, bold) + text(476, y, 10, b, bold);
  });
  stream += text(56, 60, 8, "The accompanying notes form an integral part of the consolidated financial statements.");
  const PAGES = 240;
  const objects = [];
  objects[1] = "<< /Type /Catalog /Pages 2 0 R >>";
  const kids = Array.from({ length: PAGES }, (_, i) => `${6 + i} 0 R`).join(" ");
  objects[2] = `<< /Type /Pages /Kids [${kids}] /Count ${PAGES} >>`;
  objects[3] = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>";
  objects[4] = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>";
  objects[5] = `<< /Length ${stream.length} >>\nstream\n${stream}endstream`;
  for (let i = 0; i < PAGES; i++) {
    objects[6 + i] = "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 5 0 R /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>";
  }
  let pdf = "%PDF-1.4\n";
  const offsets = [];
  for (let n = 1; n < objects.length; n++) {
    offsets[n] = pdf.length;
    pdf += `${n} 0 obj\n${objects[n]}\nendobj\n`;
  }
  const xref = pdf.length;
  pdf += `xref\n0 ${objects.length}\n0000000000 65535 f \n`;
  for (let n = 1; n < objects.length; n++) pdf += `${String(offsets[n]).padStart(10, "0")} 00000 n \n`;
  pdf += `trailer\n<< /Size ${objects.length} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return pdf;
}
const PDF = statementPdf();

// ----------------------------------------------------------------- sessions

const session = {
  research_session_id: "s-tcs",
  title: "TCS margins and growth, FY2023-24 to FY2025-26",
  description: "Operating margin, revenue growth and what management said drove them.",
  status: "active",
  company_id: "c-tcs",
  conversation_id: "v-margin",
  created_at: ago(30),
  updated_at: ago(0.4),
};

const findings = [
  {
    finding_id: "f-1",
    research_session_id: "s-tcs",
    run_id: "r-margin",
    title: "Operating margin stayed between 24.3% and 24.6%",
    description: "Three years of consolidated operating margin, each tied to the table it was printed in.",
    type: "figure",
    status: "verified",
    claims: marginClaims.slice(0, 3),
    concepts: [],
    fiscal_years: ["FY2023-24", "FY2024-25", "FY2025-26"],
    evidence_ids: ["ev-m1", "ev-m2", "ev-m3"],
    created_at: ago(0.4),
  },
  {
    finding_id: "f-2",
    research_session_id: "s-tcs",
    run_id: "r-margin",
    title: "The FY2024-25 dip was wages and third-party costs",
    description: "",
    type: "qualitative",
    status: "verified",
    claims: [marginClaims[4]],
    concepts: [],
    fiscal_years: ["FY2024-25"],
    evidence_ids: ["ev-m5"],
    created_at: ago(0.4),
  },
  {
    finding_id: "f-3",
    research_session_id: "s-tcs",
    run_id: "r-margin",
    title: "Company-wide attrition could not be confirmed",
    description: "The Report states attrition for IT services only.",
    type: "figure",
    status: "unsupported",
    claims: [marginClaims[5]],
    concepts: [],
    fiscal_years: ["FY2025-26"],
    evidence_ids: ["ev-m6"],
    created_at: ago(0.4),
  },
];

const snapshot = (id, page, doc = "d-tcs-26") => ({
  evidence_id: id, kind: "fact", found: true, doc_id: doc, doc_key: "TCS-Annual-Report-2025-26.pdf", report_version: 1,
  company_id: "c-tcs", fiscal_year: "FY2025-26", page, section: "Management Discussion and Analysis", basis: "consolidated",
  location: {}, content: "", created_at: ago(0.4),
});

const results = {
  research_session_id: "s-tcs",
  analytics: ["FY2023-24", "FY2024-25", "FY2025-26"].map((fy, i) => ({
    analytics_result_id: `ar-${i}`, research_session_id: "s-tcs", run_id: "r-margin", metric: "operating_margin", company_id: "c-tcs",
    fiscal_year: fy, basis: "consolidated", status: "computed", value: ["24.6%", "24.3%", "24.5%"][i], unit: "%",
    formula: "operating_profit / revenue_from_operations", inputs: [], reasons: [], warnings: i === 0 ? ["Operating profit read from the MD&A table, not the face of the statement."] : [],
    created_at: ago(0.4),
  })),
  comparisons: [
    { comparison_result_id: "cr-1", research_session_id: "s-tcs", run_id: "r-margin", mode: "periods", measure_kind: "metric", measure: "operating_margin", comparable: true, subjects: [], values: [], verdicts: [], reasons: [], created_at: ago(0.4) },
    { comparison_result_id: "cr-2", research_session_id: "s-tcs", run_id: "r-margin", mode: "companies", measure_kind: "metric", measure: "attrition", comparable: false, subjects: [], values: [], verdicts: [], reasons: ["TCS reports attrition for IT services only; Infosys reports it company-wide."], created_at: ago(0.4) },
  ],
};

// ------------------------------------------------------------------- routes

export const routes = [
  ["GET", /^\/api\/v1\/conversations$/, (url) => {
    const q = (url.searchParams.get("q") ?? "").toLowerCase();
    return { conversations: conversations.filter((c) => !q || c.title.toLowerCase().includes(q)), next_cursor: null };
  }],
  ["GET", /^\/api\/v1\/conversations\/([^/]+)$/, (_url, m) => conversations.find((c) => c.conversation_id === m[1]) ?? { __raw: { status: 404, contentType: "application/json", body: JSON.stringify({ detail: "This conversation does not exist, or is not yours." }) } }],
  ["GET", /^\/api\/v1\/conversations\/([^/]+)\/messages$/, (_url, m) =>
    threads[m[1]]
      ? { conversation_id: m[1], messages: threads[m[1]] }
      : { __raw: { status: 404, contentType: "application/json", body: JSON.stringify({ detail: "This conversation does not exist, or is not yours." }) } }],
  ["GET", /^\/api\/v1\/conversations\/([^/]+)\/events$/, (_url, m, req) => {
    const events = feeds[m[1]] ?? [];
    const open = m[1] === "v-running";
    if ((req.headers().accept ?? "").includes("text/event-stream")) {
      return { __raw: { status: 200, contentType: "text/event-stream", body: sse(events, { open }) } };
    }
    return { conversation_id: m[1], events: [], finished: !open };
  }],
  ["GET", /^\/api\/v1\/companies\/([^/]+)\/reports$/, (_url, m) => ({
    reports: (m[1] === "c-airtel" ? ["FY2024-25", "FY2023-24", "FY2022-23"] : ["FY2025-26", "FY2024-25", "FY2023-24", "FY2022-23"]).map((fy, i) => ({
      doc_id: `d-${m[1]}-${i}`, doc_key: `${m[1]}-${fy}.pdf`, filename: `${m[1]}-${fy}.pdf`, company_id: m[1], fiscal_year: fy,
      bases_present: ["consolidated", "standalone"], candidates: null, failed_stage: null, fiscal_year_confidence: "high",
      fiscal_year_method: "cover", fiscal_year_reason: null, last_change: null, link_method: "cin", link_reason: null,
      link_status: "linked", page_count: 320, period_end: null, period_start: null,
    })),
  })],
  ["GET", /^\/api\/v1\/companies\/([^/]+)$/, (_url, m) => ({ id: m[1], cin: "L22210MH1995PLC084781", name: COMPANIES[m[1]] ?? "Larsen & Toubro Limited", sector: null })],
  ["GET", /^\/api\/v1\/evidence\/(.+)$/, (_url, m) => evidenceBody(decodeURIComponent(m[1]))],
  ["GET", /^\/documents\/([^/]+)\/file$/, () => ({ __raw: { status: 200, contentType: "application/pdf", body: PDF } })],
  ["GET", /^\/api\/v1\/research$/, { sessions: [session] }],
  ["GET", /^\/api\/v1\/research\/s-tcs$/, session],
  ["GET", /^\/api\/v1\/research\/s-tcs\/findings$/, { findings }],
  ["GET", /^\/api\/v1\/research\/s-tcs\/evidence$/, { evidence: [snapshot("ev-m1", 31, "d-tcs-24"), snapshot("ev-m2", 33, "d-tcs-25"), snapshot("ev-m3", 34), snapshot("ev-m5", 36, "d-tcs-25"), snapshot("ev-m6", 58)] }],
  ["GET", /^\/api\/v1\/research\/s-tcs\/results$/, results],
  ["GET", /^\/api\/v1\/research-reports$/, { reports: [] }],
];
