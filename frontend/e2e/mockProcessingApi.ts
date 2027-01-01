import type { Page, Route } from "@playwright/test";

import states from "../test/processing-states.json";

/** The few answers the report-processing journey needs, for a run without a
 *  backend (`E2E_MOCK_API=1`). Each upload goes through what the real API would
 *  say of it, one state per look; the one for `REFUSED_YEAR` is refused by OCR. */
const API = process.env.E2E_API_URL ?? "http://localhost:8000";

const REFUSED_YEAR = "FY2024-25";

const COMPANY = {
  id: "c1", cin: "L29100MH1998PLC123456", name: "Meridian Harness Components Limited", sector: null,
  report_count: 0, latest_fiscal_year: null, last_activity_at: null,
};
type State = Exclude<keyof typeof states, "base">;
interface Report {
  doc_id: string;
  filename: string;
  fiscal_year: string;
  ahead: State[];
  state: State;
}

export async function mockProcessingApi(page: Page) {
  const reports: Report[] = [];
  const shown = ({ doc_id, filename, fiscal_year, state }: Report) => ({
    doc_id, filename, fiscal_year, doc_key: doc_id, version: 1, fiscal_year_confidence: "high", report_type: "annual_report",
    company_id: COMPANY.id, link_status: "linked", candidates: null, last_change: null, existing_report: null,
    bases_present: [], page_count: 6, uploaded_at: new Date().toISOString(),
    processing_status: "processing", stages_done: 0, stages_total: 4, failed_stage: null,
    processing: { ...states.base, ...states[state] },
  });
  const handlers: [string, RegExp, (route: Route, id: string) => unknown][] = [
    ["POST", /^\/auth\/(login|refresh)$/, () => ({ access_token: "mock", expires_in: 900 })],
    ["GET", /^\/api\/v1\/companies$/, () => ({ companies: [COMPANY] })],
    ["GET", /^\/api\/v1\/companies\/c1$/, () => ({ ...COMPANY, identifiers: [] })],
    ["GET", /^\/api\/v1\/companies\/c1\/identifiers$/, () => ({ identifiers: [] })],
    ["GET", /^\/api\/v1\/workspaces$/, () => ({ workspaces: [] })],
    ["GET", /^\/api\/v1\/reports\/awaiting-confirmation$/, () => ({ reports: [] })],
    ["GET", /^\/api\/v1\/companies\/c1\/reports$/, () => {
      for (const r of reports) r.state = r.ahead.shift() ?? r.state;
      return { reports: reports.map(shown) };
    }],
    ["POST", /^\/api\/v1\/companies\/c1\/reports$/, (route) => {
      const form = route.request().postDataBuffer()!.toString("latin1");
      const fiscalYear = /FY\d{4}-\d{2}/.exec(form)![0];
      const refused = fiscalYear === REFUSED_YEAR;
      const report: Report = {
        doc_id: `d${reports.length + 1}`,
        filename: /filename="([^"]+)"/.exec(form)![1],
        fiscal_year: fiscalYear,
        state: "waiting",
        ahead: refused ? ["processing", "stopped"] : ["processing", "processing", "finished"],
      };
      reports.push(report);
      return { report: shown(report), created: true, ingestion_started: true };
    }],
    ["POST", /^\/api\/v1\/reports\/([^/]+)\/processing\/retry$/, (route, id) => {
      const report = reports.find((r) => r.doc_id === id)!;
      const agreed = route.request().postDataJSON() as { accepted_cost_inr?: number };
      if ((agreed.accepted_cost_inr ?? 0) < states.stopped.retry_cost_inr) throw new Error("the cost was not accepted");
      report.state = "waiting";
      report.ahead = ["processing", "finished"];
      return { ...states.base, ...states.waiting };
    }],
  ];
  await page.route(`${API}/**`, async (route) => {
    const request = route.request();
    const origin = request.headers().origin ?? "*";
    const headers = {
      "access-control-allow-origin": origin, "access-control-allow-credentials": "true",
      "access-control-allow-headers": "authorization,content-type", "access-control-allow-methods": "GET,POST",
    };
    if (request.method() === "OPTIONS") return route.fulfill({ status: 204, headers });
    const { pathname } = new URL(request.url());
    for (const [method, path, answer] of handlers) {
      const match = method === request.method() ? path.exec(pathname) : null;
      if (match) return route.fulfill({ headers, json: answer(route, match[1]) });
    }
    return route.fulfill({ status: 404, headers, json: { detail: "not mocked" } });
  });
}
