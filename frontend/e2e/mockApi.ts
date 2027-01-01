import type { Page, Route } from "@playwright/test";

/** Method, path, and the answer; `id` is the path's first group. */
export type Handler = [method: string, path: RegExp, answer: (route: Route, id: string) => unknown];

const API = process.env.E2E_API_URL ?? "http://localhost:8000";

export const COMPANY = {
  id: "c1", cin: "L29100MH1998PLC123456", name: "Meridian Harness Components Limited", sector: null,
  report_count: 0, latest_fiscal_year: null, last_activity_at: null,
};

/** What every page asks for. */
export const SHELL: Handler[] = [
  ["POST", /^\/auth\/(login|refresh)$/, () => ({ access_token: "mock", expires_in: 900 })],
  ["GET", /^\/api\/v1\/companies$/, () => ({ companies: [COMPANY] })],
  ["GET", /^\/api\/v1\/companies\/c1$/, () => ({ ...COMPANY, identifiers: [] })],
  ["GET", /^\/api\/v1\/companies\/c1\/identifiers$/, () => ({ identifiers: [] })],
  ["GET", /^\/api\/v1\/workspaces$/, () => ({ workspaces: [] })],
  ["GET", /^\/api\/v1\/reports\/awaiting-confirmation$/, () => ({ reports: [] })],
];

/** What an upload's form says. */
export function uploadOf(route: Route) {
  const form = route.request().postDataBuffer()!.toString("latin1");
  return {
    filename: /filename="([^"]+)"/.exec(form)![1],
    fiscalYear: /FY\d{4}-\d{2}/.exec(form)![0],
    batchId: /name="batch_id"\r\n\r\n([^\r]+)/.exec(form)?.[1],
  };
}

/** Answers the API's requests without an API; 404 for what nobody thought of. */
export async function mockApi(page: Page, handlers: Handler[]) {
  await page.route(`${API}/**`, async (route) => {
    const request = route.request();
    const headers = {
      "access-control-allow-origin": request.headers().origin ?? "*", "access-control-allow-credentials": "true",
      "access-control-allow-headers": "authorization,content-type,idempotency-key",
      "access-control-allow-methods": "GET,POST,PATCH,DELETE",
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
