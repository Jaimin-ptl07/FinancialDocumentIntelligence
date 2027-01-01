// Fixtures for the Company detail screens (Phase 4). Invented figures in the
// shape of the real API. Three companies carry the states:
//   c-tcs    four reports, three years of facts, research, activity
//   c-airtel one report failed and one still processing; no facts yet
//   c-sun    no reports at all

import { processingIn } from "./fixtures-processing.mjs";

// Relative to the moment the shots are taken, so nothing reads as the future.
const day = (n) => new Date(Date.now() - 600_000 - n * 86_400_000).toISOString();
const CRORE = 1e7;
const unit = { label: "₹ crore", currency: "INR", scale: "10000000", printed: "₹ in crore", source: "table" };

// ------------------------------------------------------------------ reports

export const report = (over) => ({
  doc_id: "d-tcs-26", doc_key: "company/c-tcs/FY2025-26/annual_report", version: 1,
  filename: "TCS-Annual-Report-2025-26.pdf", fiscal_year: "FY2025-26", fiscal_year_confidence: "high",
  fiscal_year_reason: null, fiscal_year_method: null, period_start: "2025-04-01", period_end: "2026-03-31",
  report_type: "annual_report", company_id: "c-tcs", link_status: "linked", link_method: "cin", link_reason: null,
  candidates: null, last_change: null, bases_present: ["consolidated", "standalone"], processing_status: "ready", processing: processingIn("finished"),
  page_count: 348, uploaded_at: day(2), stages_done: 21, stages_total: 21, failed_stage: null, ...over,
});

const reportsByCompany = {
  "c-tcs": [
    report({}),
    report({ doc_id: "d-tcs-25", filename: "TCS-Annual-Report-2024-25.pdf", fiscal_year: "FY2024-25", version: 2, page_count: 336, uploaded_at: day(40), doc_key: "company/c-tcs/FY2024-25/annual_report" }),
    report({ doc_id: "d-tcs-24", filename: "TCS-Annual-Report-2023-24.pdf", fiscal_year: "FY2023-24", page_count: 352, uploaded_at: day(41), doc_key: "company/c-tcs/FY2023-24/annual_report" }),
    report({ doc_id: "d-tcs-23", filename: "TCS-Annual-Report-2022-23.pdf", fiscal_year: "FY2022-23", page_count: 344, uploaded_at: day(41), doc_key: "company/c-tcs/FY2022-23/annual_report" }),
  ],
  "c-airtel": [
    report({
      doc_id: "d-air-26", company_id: "c-airtel", filename: "Bharti-Airtel-Integrated-Report-2025-26.pdf",
      processing_status: "processing", processing: processingIn("processing"), stages_done: 9, stages_total: 21, bases_present: [], page_count: 412, uploaded_at: day(0.01),
    }),
    report({
      doc_id: "d-air-25", company_id: "c-airtel", filename: "Bharti-Airtel-Integrated-Report-2024-25.pdf", fiscal_year: "FY2024-25",
      processing_status: "failed", processing: processingIn("stopped"), failed_stage: "structure", stages_done: 2, stages_total: 21, bases_present: [], page_count: 398, uploaded_at: day(0.02),
    }),
    report({
      doc_id: "d-air-xx", company_id: "c-airtel", filename: "Airtel-Africa-plc-Annual-Report-2025.pdf", fiscal_year: "FY2024-25",
      link_status: "awaiting_confirmation", link_method: "asserted_by_invitee",
      link_reason: "Uploaded into Bharti Airtel Limited, but the report prints the name of Airtel Africa plc and no CIN.",
      processing: processingIn("with_gaps", { message: "Search ready. Figures waiting for you to confirm the Company", figures: "needs_confirmation", gaps: ["Figures waiting for you to confirm the Company"], can_retry: false }),
      candidates: { cins: [], names: ["Airtel Africa plc"], companies: [] }, page_count: 286, uploaded_at: day(0.03),
    }),
  ],
  "c-sun": [],
};

// ------------------------------------------------------------------- facts

const FIGURES = {
  "c-tcs": {
    consolidated: {
      RFOGRS: { "FY2022-23": 225458, "FY2023-24": 240893, "FY2024-25": 255324, "FY2025-26": 267021 },
      RFONET: {},
      PBTR: { "FY2022-23": 56907, "FY2023-24": 61997, "FY2024-25": 65331, "FY2025-26": 68448 },
      PATR: { "FY2022-23": 42303, "FY2023-24": 46099, "FY2024-25": 48797, "FY2025-26": 51206 },
      TOTEQNR: { "FY2022-23": 91206, "FY2023-24": 91319, "FY2024-25": 95771, "FY2025-26": 101842 },
      TOTBOR: {},
      TOTFC: { "FY2022-23": 779, "FY2023-24": 778, "FY2024-25": 796, "FY2025-26": 812 },
    },
    standalone: {
      RFOGRS: { "FY2022-23": 190354, "FY2023-24": 202359, "FY2024-25": 214853, "FY2025-26": 224310 },
      PBTR: { "FY2022-23": 52211, "FY2023-24": 57805, "FY2024-25": 62031, "FY2025-26": 64120 },
      PATR: { "FY2022-23": 39106, "FY2023-24": 43559, "FY2024-25": 48057, "FY2025-26": 49670 },
      TOTEQNR: { "FY2022-23": 74538, "FY2023-24": 72120, "FY2024-25": 75617, "FY2025-26": 79830 },
    },
  },
};

const PAGES = { RFOGRS: 212, PBTR: 212, PATR: 212, TOTEQNR: 210, TOTFC: 212 };
const DOC_OF = { "FY2025-26": "d-tcs-26", "FY2024-25": "d-tcs-25", "FY2023-24": "d-tcs-24", "FY2022-23": "d-tcs-23" };

function fact(concept, fiscal_year, basis, crore) {
  const evidence_id = `ev-${concept}-${fiscal_year}`;
  // FY2023-24 revenue was restated in the next year's report.
  const restated = concept === "RFOGRS" && fiscal_year === "FY2023-24" && basis === "consolidated";
  const selected = {
    id: `o-${concept}-${fiscal_year}`, doc_id: restated ? "d-tcs-25" : DOC_OF[fiscal_year], doc_key: null, version: 1,
    report_fiscal_year: restated ? "FY2024-25" : fiscal_year, column: restated ? "prior" : "current", source: "statement",
    value: String(crore), printed: crore.toLocaleString("en-IN"), unit, normalised: String(crore * CRORE),
    period_kind: "duration", period_end: null, label: concept, page: PAGES[concept] ?? 212, table_index: 2,
    evidence_id, line_item_evidence_id: null, validation: "passed", confidence: null, inputs: [],
  };
  return {
    concept, fiscal_year, basis, status: "reported", value: String(crore), printed: crore.toLocaleString("en-IN"), unit,
    normalised: String(crore * CRORE), period_kind: "duration", period_end: null, validation: "passed", restated,
    restatement: restated
      ? { original: { ...selected, id: "o-orig", doc_id: "d-tcs-24", report_fiscal_year: "FY2023-24", column: "current", value: "240120", printed: "2,40,120", normalised: String(240120 * CRORE), page: 208, evidence_id: "ev-orig" }, difference: String(773 * CRORE) }
      : null,
    sources_differ: null, derived: null, evidence_ids: [evidence_id], selected, observations: [], checks: [],
  };
}

function history(companyId, url) {
  const basis = url.searchParams.get("basis") ?? "consolidated";
  const concepts = url.searchParams.getAll("concept");
  const figures = FIGURES[companyId]?.[basis] ?? {};
  const years = [...new Set(Object.values(figures).flatMap((row) => Object.keys(row)))].sort();
  return {
    company_id: companyId, basis, fiscal_years: years,
    rows: concepts.map((concept) => ({
      concept,
      cells: years.map((fiscal_year) => {
        const crore = figures[concept]?.[fiscal_year];
        return crore === undefined
          ? { fiscal_year, fact: null, gap: "Not reported in any report read for this year" }
          : { fiscal_year, fact: fact(concept, fiscal_year, basis, crore), gap: null };
      }),
    })),
  };
}

const metrics = [
  { name: "revenue_growth", label: "Revenue growth", formula: "(revenue - revenue_prior) / revenue_prior x 100", description: "Year-on-year growth in revenue from operations.", unit: "percent", inputs: [{ name: "revenue", concepts: ["RFOGRS", "RFONET"] }] },
  { name: "ebitda_margin", label: "EBITDA margin", formula: "(PB3NTAX + TOTFC + DEPEXP - TOTOTIN) / revenue x 100", description: "EBITDA composed from its components over revenue.", unit: "percent", inputs: [{ name: "finance_costs", concepts: ["TOTFC"] }, { name: "depreciation", concepts: ["DEPEXP"] }, { name: "other_income", concepts: ["TOTOTIN"] }] },
  { name: "pat_margin", label: "PAT margin", formula: "PATR / revenue x 100", description: "Profit after tax over revenue from operations.", unit: "percent", inputs: [{ name: "profit_after_tax", concepts: ["PATR"] }] },
  { name: "return_on_equity", label: "Return on equity", formula: "PATR / TOTEQNR x 100", description: "Profit after tax over total equity.", unit: "percent", inputs: [{ name: "total_equity", concepts: ["TOTEQNR"] }] },
  { name: "debt_to_equity", label: "Debt to equity", formula: "TOTBOR / TOTEQNR", description: "Total borrowings over total equity.", unit: "ratio", inputs: [{ name: "total_borrowings", concepts: ["TOTBOR"] }] },
];

const EBITDA_MARGIN = { "FY2022-23": 26.3, "FY2023-24": 26.9, "FY2024-25": 26.4, "FY2025-26": 26.8 };

function calculate(body) {
  const figures = FIGURES[body.company_id]?.[body.basis] ?? {};
  const results = body.fiscal_years.map((fiscal_year) => {
    const revenue = figures.RFOGRS?.[fiscal_year];
    const pat = figures.PATR?.[fiscal_year];
    const base = { metric: body.metric, company_id: body.company_id, fiscal_year, basis: body.basis, unit: "percent", normalised: null, period_end: null, warnings: [] };
    const input = (name, concept, value) => ({ name, concept, fiscal_year, value: value === undefined ? null : String(value), unit: "₹ crore", normalised: value === undefined ? null : String(value * CRORE), status: value === undefined ? "missing" : "reported", evidence_ids: value === undefined ? [] : [`ev-${concept}-${fiscal_year}`] });
    if (body.metric === "pat_margin") {
      const ok = revenue !== undefined && pat !== undefined;
      return { ...base, formula: "PATR / revenue x 100", status: ok ? "ok" : "missing_input", value: ok ? ((pat / revenue) * 100).toFixed(4) : null, inputs: [input("profit_after_tax", "PATR", pat), input("revenue", "RFOGRS", revenue)], reasons: ok ? [] : ["revenue and profit after tax are not both reported for this year"] };
    }
    if (body.metric === "ebitda_margin") {
      const ok = body.basis === "consolidated" && EBITDA_MARGIN[fiscal_year] !== undefined && revenue !== undefined;
      return { ...base, formula: "(PB3NTAX + TOTFC + DEPEXP - TOTOTIN) / revenue x 100", status: ok ? "ok" : "missing_input", value: ok ? String(EBITDA_MARGIN[fiscal_year]) : null, inputs: [input("revenue", "RFOGRS", revenue)], reasons: ok ? [] : ["depreciation is not reported on this basis"] };
    }
    const equity = figures.TOTEQNR?.[fiscal_year];
    const ok = pat !== undefined && equity !== undefined;
    return { ...base, metric: body.metric, formula: "PATR / TOTEQNR x 100", status: ok ? "ok" : "missing_input", value: ok ? ((pat / equity) * 100).toFixed(4) : null, inputs: [input("profit_after_tax", "PATR", pat), input("total_equity", "TOTEQNR", equity)], reasons: ok ? [] : ["total equity is not reported for this year"] };
  });
  return { results };
}

// --------------------------------------------------------------- everything else

const identifiers = {
  "c-tcs": [
    { id: "i1", type: "nse_symbol", value: "TCS" },
    { id: "i2", type: "bse_code", value: "532540" },
    { id: "i3", type: "isin", value: "INE467B01029" },
    { id: "i4", type: "alias", value: "Tata Consultancy" },
  ],
  "c-airtel": [
    { id: "i5", type: "nse_symbol", value: "BHARTIARTL" },
    { id: "i6", type: "bse_code", value: "532454" },
    { id: "i7", type: "isin", value: "INE397D01024" },
  ],
  "c-sun": [{ id: "i8", type: "nse_symbol", value: "SUNPHARMA" }, { id: "i9", type: "isin", value: "INE044A01036" }],
};

const workspaceMembers = {
  "w-it": { id: "w-it", name: "IT services peers", companies: [{ id: "c-tcs", cin: "L22210MH1995PLC084781", name: "Tata Consultancy Services Limited" }, { id: "c-infy", cin: "L85110KA1981PLC013115", name: "Infosys Limited" }] },
  "w-n50": { id: "w-n50", name: "Nifty 50 coverage", companies: [{ id: "c-tcs", cin: "L22210MH1995PLC084781", name: "Tata Consultancy Services Limited" }, { id: "c-airtel", cin: "L74899HR1995PLC095967", name: "Bharti Airtel Limited" }] },
};

const conversations = [
  { conversation_id: "v-1", title: "How has TCS's operating margin moved over three years?", company_id: "c-tcs", company_ids: ["c-tcs"], messages: 6, created_at: day(0.2), updated_at: day(0.1) },
  { conversation_id: "v-2", title: "Compare revenue growth: TCS and Infosys, FY2024 to FY2026", company_id: null, company_ids: ["c-tcs", "c-infy"], messages: 4, created_at: day(1), updated_at: day(1) },
  { conversation_id: "v-5", title: "What drove the change in employee benefit expense in FY2025-26?", company_id: "c-tcs", company_ids: ["c-tcs"], messages: 3, created_at: day(3), updated_at: day(3) },
  { conversation_id: "v-6", title: "Contingent liabilities and tax disputes disclosed in the notes", company_id: "c-tcs", company_ids: ["c-tcs"], messages: 5, created_at: day(9), updated_at: day(8) },
  { conversation_id: "v-7", title: "Dividend per share and payout ratio since FY2022-23", company_id: "c-tcs", company_ids: ["c-tcs"], messages: 2, created_at: day(31), updated_at: day(30) },
];

const event = (id, n, action, path, summary, over = {}) => ({
  id, action, actor_kind: "user", company_id: "c-tcs", details: {}, occurred_at: day(n), path, request_id: null,
  source_table: null, subject_id: id, subject_type: "report", summary, user_email: "meera.iyer@example.com", user_id: "u-1", ...over,
});
const auditEvents = [
  event("e-1", 0.05, "conversation.message_posted", "research", "asked a research question about operating margin"),
  event("e-2", 0.3, "extraction_run.started", "extraction", "started an extraction run of Key financials v4 over 2 reports", { actor_kind: "agent" }),
  event("e-3", 1.1, "extracted_value.reviewed", "extraction", "reviewed the extracted value Revenue from operations for FY2025-26", { user_email: "arjun.nair@example.com" }),
  event("e-4", 2, "report.uploaded", "filings", "uploaded TCS-Annual-Report-2025-26.pdf into a Company as version 1"),
  event("e-5", 2.05, "company.identifier_added", "filings", "added the isin INE467B01029 to a Company"),
  event("e-6", 40, "report.uploaded", "filings", "uploaded TCS-Annual-Report-2024-25.pdf into a Company as version 2 (replacing version 1)", { user_email: "arjun.nair@example.com" }),
  event("e-7", 40.2, "report.fiscal_year_corrected", "filings", "corrected the fiscal year of TCS-Annual-Report-2023-24.pdf to FY2023-24", { actor_kind: "system", user_email: null, user_id: null }),
  event("e-8", 41, "company.created", "filings", "created Company Tata Consultancy Services Limited"),
];

// A one-page statement, repeated, so the viewer and the Evidence panel have
// a real page to draw. Written by hand: no PDF library is involved.
function statementPdf(pages = 3) {
  const rows = [
    ["Revenue from operations", "2,67,021", "2,55,324"],
    ["Other income", "4,312", "3,962"],
    ["Total income", "2,71,333", "2,59,286"],
    ["Employee benefit expenses", "1,52,680", "1,45,788"],
    ["Cost of equipment and software licences", "4,930", "3,702"],
    ["Finance costs", "812", "796"],
    ["Depreciation and amortisation expense", "5,560", "5,242"],
    ["Other expenses", "38,903", "38,427"],
    ["Total expenses", "2,02,885", "1,93,955"],
    ["Profit before tax", "68,448", "65,331"],
    ["Tax expense", "17,242", "16,534"],
    ["Profit for the year", "51,206", "48,797"],
  ];
  const esc = (t) => t.replace(/[()\\]/g, "\\$&");
  const text = (font, size, x, y, t) => `BT /${font} ${size} Tf ${x} ${y} Td (${esc(t)}) Tj ET\n`;
  let stream = text("F2", 13, 56, 770, "Tata Consultancy Services Limited");
  stream += text("F2", 11, 56, 750, "Consolidated Statement of Profit and Loss");
  stream += text("F1", 9, 56, 735, "for the year ended March 31, 2026");
  stream += text("F1", 8, 470, 735, "(Rs. crore)");
  stream += text("F2", 9, 380, 710, "Year ended") + text("F2", 9, 470, 710, "Year ended");
  stream += text("F2", 9, 380, 698, "March 31, 2026") + text("F2", 9, 470, 698, "March 31, 2025");
  stream += "0.6 w 56 690 m 540 690 l S\n";
  rows.forEach(([label, current, prior], i) => {
    const y = 672 - i * 22;
    const bold = /^Total|^Profit/.test(label) ? "F2" : "F1";
    stream += text(bold, 10, 56, y, label) + text(bold, 10, 400, y, current) + text(bold, 10, 490, y, prior);
  });
  stream += text("F1", 8, 56, 380, "See accompanying notes forming part of the consolidated financial statements.");
  const objects = [];
  const kids = Array.from({ length: pages }, (_, i) => `${5 + i} 0 R`).join(" ");
  objects.push("<< /Type /Catalog /Pages 2 0 R >>");
  objects.push(`<< /Type /Pages /Kids [${kids}] /Count ${pages} >>`);
  objects.push("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>");
  objects.push("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>");
  for (let i = 0; i < pages; i += 1) {
    objects.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents ${5 + pages} 0 R >>`);
  }
  objects.push(`<< /Length ${stream.length} >>\nstream\n${stream}endstream`);
  let out = "%PDF-1.4\n";
  const offsets = objects.map((body, i) => {
    const at = out.length;
    out += `${i + 1} 0 obj\n${body}\nendobj\n`;
    return at;
  });
  const xref = out.length;
  out += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  out += offsets.map((o) => `${String(o).padStart(10, "0")} 00000 n \n`).join("");
  out += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, "latin1");
}
const pdf = statementPdf();

// The FOG artifacts behind the viewer's panels.
const fogFacts = { RFOGRS: 267021, TOTOTIN: 4312, EBE: 152680, TOTFC: 812, DEPEXP: 5560, OTHEXP: 38903, PBTR: 68448, TAXEXP: 17242, PATR: 51206, TOTEQNR: 101842 };
const fogLabels = { RFOGRS: "Revenue from operations", TOTOTIN: "Other income", EBE: "Employee benefit expenses", TOTFC: "Finance costs", DEPEXP: "Depreciation and amortisation expense", OTHEXP: "Other expenses", PBTR: "Profit before tax", TAXEXP: "Tax expense", PATR: "Profit for the year", TOTEQNR: "Total equity" };
const fogMethods = { RFOGRS: ["lexical:section:name", 1], TOTOTIN: ["lexical:name", 1], EBE: ["memory", 1], TOTFC: ["lexical:name", 1], DEPEXP: ["llm", 0], OTHEXP: ["lexical:name", 0.72], PBTR: ["lexical:section:name", 0.9], TAXEXP: ["llm", 0], PATR: ["lexical:name", 1] };
const artifacts = {
  fog_reason: {
    bases: {
      consolidated: {
        facts: fogFacts,
        contested: [
          { tag: "OTHEXP", winner: "li:OTHEXP", spread: 1204, winner_label: "Other expenses", winner_value: 38903, losers: [{ label: "Other expenses (note 16)", value: 37699 }] },
        ],
        checks: [{ rule_id: "pbt_minus_tax", expected: "51206", actual: "51206", passed: true }],
        coverage: { statements_found: 3, line_items: 164, mapped: 151 },
      },
    },
  },
  fog_mapping: {
    schema: { usable: true },
    diagnostics: { consolidated: { llm_calls: 31, lexical_hits: 118, memory_hits: 12 } },
    bases: {
      consolidated: {
        proof: Object.entries(fogMethods).map(([tag, [method, score]]) => ({ line_item: `li:${tag}`, tag, label: fogLabels[tag], method, score })),
        unmapped: [
          { reason: "model_said_unmapped", line_item: "li:u1", label: "Fees to external consultants" },
          { reason: "model_said_unmapped", line_item: "li:u2", label: "Facility expenses" },
          { reason: "no_candidate", line_item: "li:u3", label: "Project-related travel" },
        ],
      },
    },
  },
  fog_objects: {
    bases: {
      consolidated: {
        statements: [
          { statement: "profit_and_loss", footing: { checked: true, passed: true, rule: "income - expenses = profit before tax" } },
          { statement: "balance_sheet", footing: { checked: true, passed: true, rule: "equity + liabilities = total assets" } },
          { statement: "cash_flow", footing: { checked: false, passed: null, rule: "" } },
        ],
        notes: [], edges: [],
        line_items: Object.keys(fogFacts).map((tag) => ({ id: `li:${tag}`, label: fogLabels[tag], current: fogFacts[tag], page: tag === "TOTEQNR" ? 1 : 2 })),
      },
    },
  },
};

const evidence = (id) => ({
  evidence: {
    evidence_id: id, doc_id: "d-tcs-26", doc_key: "TCS-Annual-Report-2025-26.pdf", version: 1, company_id: "c-tcs",
    fiscal_year: "FY2025-26", basis: "consolidated", kind: "table_cell", page: 2, table_index: 2,
    section: "Consolidated Statement of Profit and Loss", section_type: "statement",
    content: "Revenue from operations  2,67,021  2,55,324", value: 267021, cell_refs: [], links: [], score: null,
    retrieval_path: null, retrieval_paths: [],
    bounding_regions: [{ page_number: 2, polygon: [0.7, 2.2, 7.6, 2.2, 7.6, 2.48, 0.7, 2.48] }],
  },
  context: {},
});

const allReports = Object.values(reportsByCompany).flat();

export const routes = [
  ["GET", /^\/api\/v1\/companies\/([^/]+)\/identifiers$/, (_u, m) => ({ identifiers: identifiers[m[1]] ?? [] })],
  ["GET", /^\/api\/v1\/companies\/([^/]+)\/reports$/, (_u, m) => ({ reports: reportsByCompany[m[1]] ?? [] })],
  ["GET", /^\/api\/v1\/companies\/([^/]+)\/financial-history$/, (url, m) => history(m[1], url)],
  ["GET", /^\/api\/v1\/companies\/([^/]+)\/changes$/, {
    changes: [
      { action: "create", at: day(41), invitee_id: "u-1", invitee_email: "meera.iyer@example.com", detail: { name: "Tata Consultancy Services Limited", cin: "L22210MH1995PLC084781" } },
      { action: "update", at: day(40.5), invitee_id: "u-2", invitee_email: "arjun.nair@example.com", detail: { sector: [null, "IT services"] } },
      { action: "add_identifier", at: day(2.05), invitee_id: "u-1", invitee_email: "meera.iyer@example.com", detail: { type: "isin", value: "INE467B01029" } },
    ],
  }],
  ["GET", /^\/api\/v1\/workspaces\/([^/]+)$/, (_u, m) => workspaceMembers[m[1]] ?? { id: m[1], name: "", companies: [] }],
  ["GET", /^\/api\/v1\/extraction-schemas$/, { schemas: [] }],
  ["GET", /^\/api\/v1\/analytics\/metrics$/, metrics],
  ["POST", /^\/api\/v1\/analytics\/calculate$/, (_u, _m, req) => calculate(req.postDataJSON())],
  ["POST", /^\/api\/v1\/analytics\/compare-periods$/, (_u, _m, req) => ({ ...calculate(req.postDataJSON()), comparisons: [{ comparable: true, reasons: [], warnings: [] }] })],
  ["GET", /^\/api\/v1\/conversations$/, (url) => {
    const company = url.searchParams.get("company_id");
    return { conversations: conversations.filter((c) => !company || c.company_ids.includes(company)), next_cursor: null };
  }],
  ["GET", /^\/api\/v1\/audit-events$/, (url) => ({
    all_users: true, next_cursor: null,
    events: url.searchParams.get("company_id") === "c-tcs" ? auditEvents : [],
  })],
  ["GET", /^\/api\/v1\/evidence\/([^/]+)$/, (_u, m) => evidence(m[1])],
  ["GET", /^\/api\/v1\/reports\/([^/]+)$/, (_u, m) => allReports.find((r) => r.doc_id === m[1]) ?? allReports[0]],
  ["GET", /^\/documents\/([^/]+)\/file$/, { __raw: { status: 200, contentType: "application/pdf", body: pdf } }],
  ["GET", /^\/documents\/([^/]+)\/artifacts\/(fog_objects|fog_mapping|fog_reason)$/, (_u, m) => artifacts[m[2]]],
  ["GET", /^\/documents\/([^/]+)$/, (_u, m) => {
    const r = allReports.find((x) => x.doc_id === m[1]) ?? allReports[0];
    return { id: r.doc_id, checksum: "c0ffee", filename: r.filename, byte_size: 9_400_000, doc_key: r.doc_key, version: r.version, content_type: "application/pdf" };
  }],
];
