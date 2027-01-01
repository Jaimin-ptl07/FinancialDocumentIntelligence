// Fixtures for the Companies list (Phase 3). Invented but plausible data in
// the shape of the OpenAPI types; matched before the shared fixtures.

import { processingIn } from "./fixtures-processing.mjs";

const ago = (days) => new Date(Date.now() - days * 86_400_000).toISOString();

const company = (id, name, cin, sector, report_count, latest_fiscal_year, days) => ({
  id, name, cin, sector, report_count, latest_fiscal_year, last_activity_at: days === null ? null : ago(days),
});

export const listed = [
  company("c-tcs", "Tata Consultancy Services Limited", "L22210MH1995PLC084781", "IT services", 4, "FY2025-26", 0.08),
  company("c-ril", "Reliance Industries Limited", "L17110MH1973PLC019786", "Oil, gas and consumer", 3, "FY2025-26", 0.9),
  company("c-infy", "Infosys Limited", "L85110KA1981PLC013115", "IT services", 3, "FY2025-26", 1.2),
  company("c-airtel", "Bharti Airtel Limited", "L74899HR1995PLC095967", "Telecom", 3, "FY2024-25", 2),
  company("c-hdfc", "HDFC Bank Limited", "L65920MH1994PLC080618", "Banking", 2, "FY2024-25", 5),
  company("c-icici", "ICICI Bank Limited", "L65190GJ1994PLC021012", "Banking", 2, "FY2025-26", 6),
  company("c-lt", "Larsen & Toubro Limited", "L99999MH1946PLC004768", "Engineering and construction", 2, "FY2024-25", 9),
  company("c-hul", "Hindustan Unilever Limited", "L15140MH1933PLC002030", "Consumer goods", 1, "FY2024-25", 14),
  company("c-wipro", "Wipro Limited", "L32102KA1945PLC020800", "IT services", 2, "FY2025-26", 20),
  company("c-maruti", "Maruti Suzuki India Limited", "L34103DL1981PLC011375", "Automobiles", 1, "FY2023-24", 41),
  company("c-asian", "Asian Paints Limited", "L24220MH1945PLC004598", "Consumer goods", 1, "FY2024-25", 63),
  company("c-sun", "Sun Pharmaceutical Industries Limited", "L24230GJ1993PLC019050", "Pharmaceuticals", 0, null, null),
];

const codes = {
  "c-tcs": ["TCS", "532540", "INE467B01029", ["TCS", "Tata Consultancy"]],
  "c-ril": ["RELIANCE", "500325", "INE002A01018", ["RIL", "Reliance"]],
  "c-infy": ["INFY", "500209", "INE009A01021", ["Infosys Technologies"]],
  "c-airtel": ["BHARTIARTL", "532454", "INE397D01024", ["Airtel"]],
  "c-hdfc": ["HDFCBANK", "500180", "INE040A01034", []],
  "c-icici": ["ICICIBANK", "532174", "INE090A01021", []],
  "c-lt": ["LT", "500510", "INE018A01030", ["L&T"]],
  "c-hul": ["HINDUNILVR", "500696", "INE030A01027", ["HUL"]],
  "c-wipro": ["WIPRO", "507685", "INE075A01022", []],
  "c-maruti": ["MARUTI", "532500", "INE585B01010", []],
  "c-asian": ["ASIANPAINT", "500820", "INE021A01026", []],
};

const identifiers = (id) => {
  const c = codes[id];
  if (!c) return [];
  const [nse, bse, isin, aliases] = c;
  return [
    { id: `${id}-nse`, type: "nse_symbol", value: nse },
    { id: `${id}-bse`, type: "bse_code", value: bse },
    { id: `${id}-isin`, type: "isin", value: isin },
    ...aliases.map((value, i) => ({ id: `${id}-a${i}`, type: "alias", value })),
  ];
};

// Per Company: how each filing (newest first) stands.
const standing = {
  "c-ril": ["processing", "ready", "ready"],
  "c-airtel": ["ready", "ready", "failed"],
  "c-wipro": ["processing", "ready"],
  "c-maruti": ["failed"],
};

const endYear = (fy) => Number(fy.slice(2, 6)) + 1;
const fyEnding = (year) => `FY${year - 1}-${String(year).slice(-2)}`;

const reports = (id) => {
  const c = listed.find((x) => x.id === id);
  if (!c || !c.latest_fiscal_year) return [];
  const short = (codes[id]?.[0] ?? id).toLowerCase();
  return Array.from({ length: c.report_count }, (_, i) => {
    const year = endYear(c.latest_fiscal_year) - i;
    const fy = fyEnding(year);
    const status = standing[id]?.[i] ?? "ready";
    return {
      doc_id: `${id}-d${year}`,
      doc_key: `company/${id}/${fy}/annual_report`,
      version: 1,
      filename: `${short}-annual-report-${year - 1}-${String(year).slice(-2)}.pdf`,
      fiscal_year: fy,
      fiscal_year_confidence: "high",
      fiscal_year_reason: null,
      fiscal_year_method: "cover_page",
      period_start: `${year - 1}-04-01`,
      period_end: `${year}-03-31`,
      report_type: "annual_report",
      company_id: id,
      link_status: "linked",
      link_method: "cin",
      link_reason: null,
      candidates: null,
      last_change: null,
      bases_present: ["consolidated", "standalone"],
      processing_status: status,
      processing: processingIn({ ready: "finished", failed: "stopped" }[status] ?? "processing"),
      page_count: 280 + ((year * 37 + short.length * 11) % 190),
      uploaded_at: ago(i * 30 + 1),
      stages_done: status === "ready" ? 15 : status === "failed" ? 4 : 9,
      stages_total: 15,
      failed_stage: status === "failed" ? "table_merge" : null,
    };
  });
};

const awaiting = [
  {
    ...reports("c-hdfc")[0],
    doc_id: "d-await-1",
    filename: "hdfc-integrated-report.pdf",
    fiscal_year: null,
    fiscal_year_confidence: "none",
    fiscal_year_reason: "The cover names two periods.",
    link_status: "awaiting_confirmation",
    link_reason: "The cover names two periods.",
  },
  {
    ...reports("c-lt")[0],
    doc_id: "d-await-2",
    filename: "annual-report-scan.pdf",
    company_id: null,
    link_status: "awaiting_confirmation",
    link_method: null,
    link_reason: "No CIN is printed on the first pages.",
  },
];

// Headline figures, ₹ crore, consolidated: [revenue, PBT, PAT] by FY end year.
const figures = {
  "c-tcs": { 2026: [267021, 66418, 49972], 2025: [255324, 65331, 48553] },
  "c-ril": { 2025: [964693, 106017, 81309] },
  "c-infy": { 2026: [171940, 38410, 27865], 2025: [162990, 37608, 26750] },
  "c-airtel": { 2025: [172985, 44218, 33556] },
  "c-lt": { 2025: [255734, 23220, 17673] },
  "c-hul": { 2025: [63121, 14291, 10671] },
  "c-wipro": { 2025: [89088, 17364, 13193] },
};
const CONCEPT_AT = { RFOGRS: 0, PBTR: 1, PATR: 2 };
const unit = { label: "₹ crore", currency: "INR", scale: "10000000", printed: "₹ in crore", source: "table" };

const fact = (id, concept, year, amount, basis) => {
  const fy = fyEnding(year);
  const value = String(amount);
  const printed = new Intl.NumberFormat("en-IN").format(amount);
  const observation = {
    id: `${id}-${concept}-${year}`, doc_id: `${id}-d${year}`, doc_key: `company/${id}/${fy}/annual_report`, version: 1,
    report_fiscal_year: fy, column: "current", source: "statement", value, printed, unit, normalised: `${amount}0000000`,
    period_kind: "duration", period_end: `${year}-03-31`, label: concept, page: 142, table_index: 0,
    evidence_id: `ev-${id}-${concept}-${year}`, line_item_evidence_id: null, validation: "passed", confidence: "high", inputs: [],
  };
  return {
    concept, fiscal_year: fy, basis, status: "reported", value, printed, unit, normalised: `${amount}0000000`,
    period_kind: "duration", period_end: `${year}-03-31`, validation: "passed", restated: false, restatement: null,
    sources_differ: null, derived: null, evidence_ids: [observation.evidence_id], selected: observation,
    observations: [observation], checks: [],
  };
};

const history = (id, url) => {
  const basis = url.searchParams.get("basis") ?? "consolidated";
  const concepts = url.searchParams.getAll("concept");
  const years = Object.keys(figures[id] ?? {}).map(Number).sort();
  return {
    company_id: id,
    basis,
    fiscal_years: years.map(fyEnding),
    rows: concepts.map((concept) => ({
      concept,
      cells: years.map((year) => {
        const at = CONCEPT_AT[concept];
        const amount = basis === "consolidated" && at !== undefined ? figures[id][year][at] : null;
        return { fiscal_year: fyEnding(year), fact: amount === null ? null : fact(id, concept, year, amount, basis), gap: amount === null ? "not_reported" : null };
      }),
    })),
  };
};

const workspaces = {
  "w-it": { id: "w-it", name: "IT services peers", members: ["c-tcs", "c-infy", "c-wipro"] },
  "w-n50": { id: "w-n50", name: "Nifty 50 coverage", members: listed.filter((c) => c.id !== "c-sun").map((c) => c.id) },
};

const matches = (c, q) =>
  !q ||
  c.name.toLowerCase().includes(q) ||
  c.cin.toLowerCase().includes(q) ||
  identifiers(c.id).some((i) => i.value.toLowerCase().includes(q));

export const routes = [
  ["GET", /^\/api\/v1\/companies$/, (url) => {
    const q = (url.searchParams.get("q") ?? "").trim().toLowerCase();
    return { companies: listed.filter((c) => matches(c, q)) };
  }],
  ["GET", /^\/api\/v1\/companies\/([^/]+)\/identifiers$/, (_url, m) => ({ identifiers: identifiers(m[1]) })],
  ["GET", /^\/api\/v1\/companies\/([^/]+)\/reports$/, (_url, m) => ({ reports: reports(m[1]) })],
  ["GET", /^\/api\/v1\/companies\/([^/]+)\/financial-history$/, (url, m) => history(m[1], url)],
  ["GET", /^\/api\/v1\/reports\/awaiting-confirmation$/, { reports: awaiting }],
  ["GET", /^\/api\/v1\/workspaces\/([^/]+)$/, (_url, m) => {
    const w = workspaces[m[1]] ?? workspaces["w-it"];
    return { id: w.id, name: w.name, companies: listed.filter((c) => w.members.includes(c.id)).map(({ id, cin, name, sector }) => ({ id, cin, name, sector })) };
  }],
];
