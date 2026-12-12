// Fixture data for the screenshot harness (scripts/shots/run.mjs). Invented
// figures in the shape of the real API; nothing here is read by the app.

const day = (n) => new Date(Date.UTC(2026, 11, 12, 9, 30) - n * 86_400_000).toISOString();

export const companies = [
  { id: "c-tcs", name: "Tata Consultancy Services Limited", cin: "L22210MH1995PLC084781", sector: "IT services", report_count: 4, latest_fiscal_year: 2026, last_activity_at: day(0.1) },
  { id: "c-ril", name: "Reliance Industries Limited", cin: "L17110MH1973PLC019786", sector: "Conglomerate", report_count: 3, latest_fiscal_year: 2026, last_activity_at: day(1) },
  { id: "c-airtel", name: "Bharti Airtel Limited", cin: "L74899HR1995PLC095967", sector: "Telecom", report_count: 3, latest_fiscal_year: 2025, last_activity_at: day(2) },
  { id: "c-infy", name: "Infosys Limited", cin: "L85110KA1981PLC013115", sector: "IT services", report_count: 2, latest_fiscal_year: 2026, last_activity_at: day(4) },
  { id: "c-hdfc", name: "HDFC Bank Limited", cin: "L65920MH1994PLC080618", sector: "Banking", report_count: 2, latest_fiscal_year: 2025, last_activity_at: day(9) },
  { id: "c-lt", name: "Larsen & Toubro Limited", cin: "L99999MH1946PLC004768", sector: "Engineering", report_count: 1, latest_fiscal_year: 2025, last_activity_at: day(21) },
  { id: "c-sun", name: "Sun Pharmaceutical Industries Limited", cin: "L24230GJ1993PLC019050", sector: "Pharmaceuticals", report_count: 0, latest_fiscal_year: null, last_activity_at: null },
];

export const workspaces = [
  { id: "w-it", name: "IT services peers" },
  { id: "w-n50", name: "Nifty 50 coverage" },
];

export const conversations = [
  { conversation_id: "v-1", title: "How has TCS's operating margin moved over three years?", company_id: "c-tcs", company_ids: ["c-tcs"], messages: 6, created_at: day(0.2), updated_at: day(0.1) },
  { conversation_id: "v-2", title: "Compare revenue growth: TCS and Infosys, FY2024 to FY2026", company_id: null, company_ids: ["c-tcs", "c-infy"], messages: 4, created_at: day(1), updated_at: day(1) },
  { conversation_id: "v-3", title: "Bharti Airtel net debt and finance costs", company_id: "c-airtel", company_ids: ["c-airtel"], messages: 2, created_at: day(3), updated_at: day(3) },
  { conversation_id: "v-4", title: "Reliance segment revenue, retail and digital services", company_id: "c-ril", company_ids: ["c-ril"], messages: 8, created_at: day(12), updated_at: day(11) },
];

export const documents = [
  { id: "d-tcs-26", checksum: "a1", filename: "TCS-Annual-Report-2025-26.pdf", byte_size: 9_400_000, doc_key: "TCS-Annual-Report-2025-26.pdf", version: 1, content_type: "application/pdf", stage_counts: { done: 15 } },
  { id: "d-ril-26", checksum: "a2", filename: "RIL-Integrated-Annual-Report-2025-26.pdf", byte_size: 31_000_000, doc_key: "RIL-Integrated-Annual-Report-2025-26.pdf", version: 1, content_type: "application/pdf", stage_counts: { done: 15 } },
];

export const registryContext = { env: "local", is_admin: true, prices_as_of: "2026-12-01", known_prices: {}, langfuse_url: null };

/** method + path pattern -> body (or a function of the URL / match). The
 *  first match wins; anything unmatched answers 404 and is printed, so a
 *  screen's missing fixtures show up in the run's output. */
export const routes = [
  ["POST", /^\/auth\/refresh$/, { access_token: "shots", token_type: "bearer", expires_in: 900 }],
  ["POST", /^\/auth\/logout$/, null],
  ["GET", /^\/api\/v1\/workspaces$/, { workspaces }],
  ["GET", /^\/api\/v1\/admin\/llm-registry\/context$/, registryContext],
  ["GET", /^\/api\/v1\/companies$/, (url) => {
    const q = (url.searchParams.get("q") ?? "").toLowerCase();
    return { companies: companies.filter((c) => !q || c.name.toLowerCase().includes(q) || (q === "tcs" && c.id === "c-tcs")) };
  }],
  ["GET", /^\/api\/v1\/companies\/([^/]+)$/, (_url, m) => {
    const c = companies.find((x) => x.id === m[1]) ?? companies[0];
    return { id: c.id, cin: c.cin, name: c.name, sector: c.sector };
  }],
  ["GET", /^\/api\/v1\/conversations$/, (url) => {
    const q = (url.searchParams.get("q") ?? "").toLowerCase();
    return { conversations: conversations.filter((c) => !q || c.title.toLowerCase().includes(q)), next_cursor: null };
  }],
  ["GET", /^\/documents$/, { documents, total: documents.length, limit: 200, offset: 0 }],
];
