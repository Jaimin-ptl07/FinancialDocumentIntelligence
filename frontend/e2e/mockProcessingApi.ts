import type { Page } from "@playwright/test";

import states from "../test/processing-states.json";
import { COMPANY, SHELL, mockApi, uploadOf } from "./mockApi";

/** The few answers the report-processing journey needs, for a run without a
 *  backend (`E2E_MOCK_API=1`). Each upload goes through what the real API would
 *  say of it, one state per look; the one for `REFUSED_YEAR` is refused by OCR. */
const REFUSED_YEAR = "FY2024-25";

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
  await mockApi(page, [
    ...SHELL,
    ["GET", /^\/api\/v1\/companies\/c1\/reports$/, () => {
      for (const r of reports) r.state = r.ahead.shift() ?? r.state;
      return { reports: reports.map(shown) };
    }],
    ["POST", /^\/api\/v1\/companies\/c1\/reports$/, (route) => {
      const { filename, fiscalYear } = uploadOf(route);
      const refused = fiscalYear === REFUSED_YEAR;
      const report: Report = {
        doc_id: `d${reports.length + 1}`,
        filename,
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
  ]);
}
