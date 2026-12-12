import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import { rememberWorkspace } from "@/lib/workspace";
import { companyReport, companySummary } from "@/test/fixtures";
import { V1, renderWithQuery } from "@/test/render";
import { router, server, setSearchParams } from "@/test/setup";
import CompaniesPage from "./page";

const ril = companySummary({
  id: "c-ril", cin: "L17110MH1973PLC019786", name: "Reliance Industries Limited", sector: "Oil & gas",
  report_count: 3, latest_fiscal_year: "FY2024-25", last_activity_at: "2026-11-20T09:00:00Z",
});
const tcs = companySummary({
  id: "c-tcs", cin: "L22210MH1995PLC084781", name: "Tata Consultancy Services Limited", sector: "IT services",
  report_count: 1, latest_fiscal_year: "FY2025-26", last_activity_at: "2026-11-28T09:00:00Z",
});
const sun = companySummary({
  id: "c-sun", cin: "L24230GJ1993PLC019050", name: "Sun Pharmaceutical Industries Limited", sector: "Pharmaceuticals",
  report_count: 0, latest_fiscal_year: null, last_activity_at: null,
});

const REPORTS: Record<string, ReturnType<typeof companyReport>[]> = {
  "c-ril": [
    companyReport({ doc_id: "r1", company_id: "c-ril", filename: "ril-2025.pdf", fiscal_year: "FY2024-25" }),
    companyReport({ doc_id: "r2", company_id: "c-ril", filename: "ril-2024.pdf", fiscal_year: "FY2023-24", processing_status: "processing", stages_done: 6 }),
    companyReport({ doc_id: "r3", company_id: "c-ril", filename: "ril-2023.pdf", fiscal_year: "FY2022-23", processing_status: "failed", failed_stage: "ocr" }),
  ],
  "c-tcs": [companyReport({ doc_id: "t1", company_id: "c-tcs", filename: "tcs-2026.pdf", fiscal_year: "FY2025-26" })],
  "c-sun": [],
};
const IDENTIFIERS: Record<string, { id: string; type: string; value: string }[]> = {
  "c-tcs": [
    { id: "i1", type: "nse_symbol", value: "TCS" },
    { id: "i2", type: "bse_code", value: "532540" },
    { id: "i3", type: "isin", value: "INE467B01029" },
    { id: "i4", type: "alias", value: "Tata Consultancy" },
  ],
};

const unit = { label: "₹ crore", currency: "INR", scale: "10000000", printed: "₹ in crore", source: "table" };
const fact = (concept: string, fiscal_year: string, value: string) => ({
  concept, fiscal_year, basis: "consolidated", status: "reported", value, printed: value, unit, normalised: null,
  period_kind: "duration", period_end: null, validation: "passed", restated: false, restatement: null,
  sources_differ: null, derived: null, evidence_ids: [], observations: [], checks: [],
  selected: {
    id: "o1", doc_id: "t1", doc_key: null, version: 1, report_fiscal_year: fiscal_year, column: "current", source: "statement",
    value, printed: value, unit, normalised: null, period_kind: "duration", period_end: null, label: concept, page: 120,
    table_index: 0, evidence_id: null, line_item_evidence_id: null, validation: "passed", confidence: null, inputs: [],
  },
});
const history = (rows: { concept: string; cells: { fiscal_year: string; fact: unknown; gap: string | null }[] }[]) => ({
  company_id: "c-tcs", basis: "consolidated", fiscal_years: ["FY2024-25", "FY2025-26"], rows,
});

const list = (...companies: ReturnType<typeof companySummary>[]) =>
  http.get(`${V1}/companies`, () => HttpResponse.json({ companies }));
const workspaceList = (...workspaces: { id: string; name: string }[]) =>
  http.get(`${V1}/workspaces`, () => HttpResponse.json({ workspaces }));
const waiting = (over: Partial<ReturnType<typeof companyReport>>) =>
  companyReport({ link_status: "awaiting_confirmation", fiscal_year: null, ...over });

const rowOf = async (name: string) => (await screen.findByRole("link", { name })).closest("tr")!;
const namesInOrder = () =>
  within(screen.getByRole("table", { name: "Companies" }))
    .getAllByRole("row")
    .slice(1)
    .map((row) => within(row).getAllByRole("link")[0].textContent);
/** A filter chip, by its text; a column's sort button shares the word. */
const chip = (name: string) => within(screen.getByRole("group", { name: "Filters" })).getByRole("button", { name });
const sortBy = (name: RegExp) => within(screen.getByRole("table", { name: "Companies" })).getByRole("button", { name });
const inAddress = (name: string) => new URLSearchParams(window.location.search).get(name);

beforeEach(() => {
  localStorage.clear();
  rememberWorkspace(null);
  window.history.replaceState(null, "", "/companies");
  server.use(
    http.get(`${V1}/reports/awaiting-confirmation`, () => HttpResponse.json({ reports: [] })),
    http.get(`${V1}/companies/:id/reports`, ({ params }) =>
      HttpResponse.json({ reports: REPORTS[params.id as string] ?? [] }),
    ),
    http.get(`${V1}/companies/:id/identifiers`, ({ params }) =>
      HttpResponse.json({ identifiers: IDENTIFIERS[params.id as string] ?? [] }),
    ),
    http.get(`${V1}/companies/:id/financial-history`, () => HttpResponse.json(history([]))),
  );
});

describe("Companies", () => {
  it("lists every Company and finds one by any name or ticker, keeping the search in the address", async () => {
    const asked: (string | null)[] = [];
    server.use(
      http.get(`${V1}/companies`, ({ request }) => {
        const q = new URL(request.url).searchParams.get("q");
        asked.push(q);
        return HttpResponse.json({ companies: q ? [ril] : [ril, tcs] });
      }),
    );
    renderWithQuery(<CompaniesPage />);
    expect(await screen.findByRole("link", { name: tcs.name })).toHaveAttribute("href", "/companies/c-tcs");
    const search = screen.getByLabelText("Find a Company");
    expect(search).toHaveAttribute("data-page-search");
    await userEvent.type(search, "RIL");
    await waitFor(() => expect(asked).toContain("RIL"));
    await waitFor(() => expect(screen.queryByRole("link", { name: tcs.name })).toBeNull());
    expect(screen.getByRole("link", { name: ril.name })).toBeInTheDocument();
    expect(inAddress("q")).toBe("RIL");
  });

  it("starts from the search in the address", async () => {
    const asked: (string | null)[] = [];
    server.use(
      http.get(`${V1}/companies`, ({ request }) => {
        asked.push(new URL(request.url).searchParams.get("q"));
        return HttpResponse.json({ companies: [ril] });
      }),
    );
    setSearchParams("q=reliance");
    renderWithQuery(<CompaniesPage />);
    await screen.findByRole("link", { name: ril.name });
    expect(screen.getByLabelText("Find a Company")).toHaveValue("reliance");
    expect(asked).toEqual(["reliance"]);
  });

  it("narrows to a Workspace chosen in the navigation", async () => {
    server.use(
      list(ril, tcs),
      workspaceList({ id: "w1", name: "IT services" }),
      http.get(`${V1}/workspaces/w1`, () => HttpResponse.json({ id: "w1", name: "IT services", companies: [tcs] })),
    );
    setSearchParams("workspace=w1");
    renderWithQuery(<CompaniesPage />);
    await waitFor(() => expect(chip("Workspace: IT services")).toBeInTheDocument());
    await waitFor(() => expect(screen.queryByRole("link", { name: ril.name })).toBeNull());
    expect(screen.getByRole("link", { name: tcs.name })).toBeInTheDocument();
  });

  it("narrows to the Workspace remembered from last time when the address names none", async () => {
    server.use(
      list(ril, tcs),
      workspaceList({ id: "w1", name: "IT services" }),
      http.get(`${V1}/workspaces/w1`, () => HttpResponse.json({ id: "w1", name: "IT services", companies: [tcs] })),
    );
    rememberWorkspace("w1");
    renderWithQuery(<CompaniesPage />);
    expect(await screen.findByRole("link", { name: tcs.name })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: ril.name })).toBeNull();
    expect(chip("Workspace: IT services")).toBeInTheDocument();
  });

  it("filters by a Workspace chosen on the page, remembers it, and All companies clears it", async () => {
    server.use(
      list(ril, tcs),
      workspaceList({ id: "w1", name: "IT services" }),
      http.get(`${V1}/workspaces/w1`, () => HttpResponse.json({ id: "w1", name: "IT services", companies: [tcs] })),
    );
    renderWithQuery(<CompaniesPage />);
    await screen.findByRole("link", { name: ril.name });
    await userEvent.click(chip("Workspace"));
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "IT services" }));
    await waitFor(() => expect(screen.queryByRole("link", { name: ril.name })).toBeNull());
    expect(screen.getByRole("link", { name: tcs.name })).toBeInTheDocument();
    expect(inAddress("workspace")).toBe("w1");
    expect(localStorage.getItem("fdi-workspace")).toBe("w1");

    await userEvent.click(chip("Workspace: IT services"));
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "All companies" }));
    expect(await screen.findByRole("link", { name: ril.name })).toBeInTheDocument();
    expect(inAddress("workspace")).toBeNull();
    expect(localStorage.getItem("fdi-workspace")).toBeNull();
  });

  it("creates a Workspace and switches the list to it", async () => {
    let created: unknown = null;
    let workspaces: { id: string; name: string }[] = [];
    server.use(
      list(ril, tcs),
      http.get(`${V1}/workspaces`, () => HttpResponse.json({ workspaces })),
      http.post(`${V1}/workspaces`, async ({ request }) => {
        created = await request.json();
        workspaces = [{ id: "w9", name: "Peers" }];
        return HttpResponse.json({ id: "w9", name: "Peers", companies: [] });
      }),
      http.get(`${V1}/workspaces/w9`, () => HttpResponse.json({ id: "w9", name: "Peers", companies: [] })),
    );
    renderWithQuery(<CompaniesPage />);
    await screen.findByRole("link", { name: ril.name });
    await userEvent.click(chip("Workspace"));
    await userEvent.click(await screen.findByRole("menuitem", { name: "New workspace" }));
    const dialog = await screen.findByRole("dialog", { name: "New workspace" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Create workspace" }));
    expect(within(dialog).getByText("A workspace needs a name.")).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText(/Name/), "Peers");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create workspace" }));
    await waitFor(() => expect(created).toEqual({ name: "Peers" }));
    expect(await screen.findByText("This workspace has no companies yet")).toBeInTheDocument();
    expect(localStorage.getItem("fdi-workspace")).toBe("w9");
    await userEvent.click(screen.getByRole("button", { name: "Show all companies" }));
    expect(await screen.findByRole("link", { name: ril.name })).toBeInTheDocument();
  });

  it("adds a Company to a Workspace, and takes it out, from its row", async () => {
    const calls: string[] = [];
    let members = [tcs];
    server.use(
      list(ril, tcs),
      workspaceList({ id: "w1", name: "IT services" }),
      http.get(`${V1}/workspaces/w1`, () => HttpResponse.json({ id: "w1", name: "IT services", companies: members })),
      http.put(`${V1}/workspaces/w1/companies/:id`, ({ params }) => {
        calls.push(`PUT ${String(params.id)}`);
        members = [tcs, ril];
        return HttpResponse.json({ id: "w1", name: "IT services", companies: members });
      }),
      http.delete(`${V1}/workspaces/w1/companies/:id`, ({ params }) => {
        calls.push(`DELETE ${String(params.id)}`);
        members = [tcs];
        return HttpResponse.json({ id: "w1", name: "IT services", companies: members });
      }),
    );
    renderWithQuery(<CompaniesPage />);
    const row = await rowOf(ril.name);
    await userEvent.click(await within(row).findByRole("button", { name: `Workspaces with ${ril.name}` }));
    const item = await screen.findByRole("menuitemcheckbox", { name: "IT services" });
    await waitFor(() => expect(item).not.toHaveAttribute("aria-disabled", "true"));
    expect(item).toHaveAttribute("aria-checked", "false");
    await userEvent.click(item);
    await waitFor(() => expect(calls).toEqual(["PUT c-ril"]));
    await waitFor(() =>
      expect(screen.getByRole("menuitemcheckbox", { name: "IT services" })).toHaveAttribute("aria-checked", "true"),
    );
    await userEvent.click(screen.getByRole("menuitemcheckbox", { name: "IT services" }));
    await waitFor(() => expect(calls).toEqual(["PUT c-ril", "DELETE c-ril"]));
    // Ticking a Workspace is not a click on the row: no preview opened.
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("flags a Report awaiting the Invitee's confirmation in a compact banner", async () => {
    server.use(
      list(ril),
      http.get(`${V1}/reports/awaiting-confirmation`, () =>
        HttpResponse.json({
          reports: [waiting({ doc_id: "d1", filename: "ril-ar.pdf", company_id: "c-ril", link_reason: "Two CINs are printed." })],
        }),
      ),
    );
    renderWithQuery(<CompaniesPage />);
    const flag = await screen.findByRole("region", { name: "Awaiting confirmation" });
    expect(within(flag).getByRole("link", { name: "ril-ar.pdf" })).toHaveAttribute("href", "/companies/c-ril?confirm=d1");
    expect(flag).toHaveTextContent("Two CINs are printed.");
  });

  it("counts several Reports awaiting confirmation and lists them on Review", async () => {
    server.use(
      list(ril),
      http.get(`${V1}/reports/awaiting-confirmation`, () =>
        HttpResponse.json({
          reports: [
            waiting({ doc_id: "d1", filename: "ril-ar.pdf", company_id: "c-ril", link_reason: "Two CINs are printed." }),
            waiting({ doc_id: "d2", filename: "unknown.pdf", company_id: null, link_reason: null, fiscal_year_reason: "No year is printed." }),
          ],
        }),
      ),
    );
    renderWithQuery(<CompaniesPage />);
    const flag = await screen.findByRole("region", { name: "Awaiting confirmation" });
    expect(flag).toHaveTextContent("2 reports need their company or fiscal year confirmed.");
    expect(within(flag).queryByRole("link")).toBeNull();
    await userEvent.click(within(flag).getByRole("button", { name: "Review" }));
    expect(within(flag).getByRole("link", { name: "ril-ar.pdf" })).toHaveAttribute("href", "/companies/c-ril?confirm=d1");
    expect(within(flag).getByRole("link", { name: "unknown.pdf" })).toHaveAttribute("href", "/documents/d2");
    expect(flag).toHaveTextContent("No year is printed.");
  });

  it("shows each Company's CIN, sector, filings, latest year and last activity, sortable", async () => {
    server.use(list(ril, tcs));
    renderWithQuery(<CompaniesPage />);
    const row = await rowOf(ril.name);
    expect(row).toHaveTextContent("L17110MH1973PLC019786");
    expect(within(row).getByRole("button", { name: "Copy CIN" })).toBeInTheDocument();
    expect(row).toHaveTextContent("Oil & gas");
    expect(row).toHaveTextContent("3");
    expect(row).toHaveTextContent("FY2024-25");
    const time = row.querySelector("time")!;
    expect(time).toHaveAttribute("datetime", "2026-11-20T09:00:00Z");
    expect(time.getAttribute("title")).toMatch(/20 Nov 2026/);

    expect(namesInOrder()).toEqual([ril.name, tcs.name]);
    await userEvent.click(sortBy(/Latest FY/));
    await userEvent.click(sortBy(/Latest FY/));
    expect(namesInOrder()).toEqual([tcs.name, ril.name]);
    await userEvent.click(sortBy(/Filings/));
    await userEvent.click(sortBy(/Filings/));
    expect(namesInOrder()).toEqual([ril.name, tcs.name]);
  });

  it("looks up each row's exchange codes and extraction status, and sums what is pending", async () => {
    server.use(list(ril, tcs, sun));
    renderWithQuery(<CompaniesPage />);
    expect(await within(await rowOf(tcs.name)).findByText(/NSE: TCS\s+BSE: 532540/)).toBeInTheDocument();
    expect(await within(await rowOf(tcs.name)).findByText("Extracted")).toBeInTheDocument();
    expect(await within(await rowOf(ril.name)).findByText("Failed")).toBeInTheDocument();
    // No filings: nothing to look up.
    expect(within(await rowOf(sun.name)).getByText("Not started")).toBeInTheDocument();

    const summary = screen.getByLabelText("Summary");
    expect(summary).toHaveTextContent("Companies3");
    expect(summary).toHaveTextContent("Filings4");
    await waitFor(() => expect(summary).toHaveTextContent("Pending extraction11 failed"));
    expect(summary).toHaveTextContent(tcs.name);
  });

  it("says so while the pending count covers only some Companies", async () => {
    server.use(
      list(ril, tcs),
      http.get(`${V1}/companies/c-ril/reports`, () => new Promise<never>(() => undefined)),
    );
    renderWithQuery(<CompaniesPage />);
    const summary = await screen.findByLabelText("Summary");
    await waitFor(() => expect(summary).toHaveTextContent("in 1 of 2 companies checked so far"));
  });

  it("hides a column that is empty on every row, and lets the reader bring it back", async () => {
    server.use(list({ ...ril, sector: null }, { ...tcs, sector: null }));
    renderWithQuery(<CompaniesPage />);
    await screen.findByRole("link", { name: ril.name });
    expect(screen.queryByRole("columnheader", { name: /Sector/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Columns" }));
    await userEvent.click(await screen.findByRole("menuitemcheckbox", { name: "Sector" }));
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("columnheader", { name: /Sector/ })).toBeInTheDocument();
  });

  it("filters by sector and fiscal year, in the address, and clears", async () => {
    server.use(list(ril, tcs, sun));
    renderWithQuery(<CompaniesPage />);
    await screen.findByRole("link", { name: ril.name });
    await userEvent.click(chip("Sector"));
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "IT services" }));
    await waitFor(() => expect(screen.queryByRole("link", { name: ril.name })).toBeNull());
    expect(screen.getByRole("link", { name: tcs.name })).toBeInTheDocument();
    expect(chip("Sector: IT services")).toBeInTheDocument();
    expect(inAddress("sector")).toBe("IT services");
    expect(screen.getByLabelText("Summary")).toHaveTextContent("Companies1");

    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(await screen.findByRole("link", { name: ril.name })).toBeInTheDocument();
    expect(window.location.search).toBe("");

    await userEvent.click(chip("Latest FY"));
    await userEvent.click(await screen.findByRole("menuitemradio", { name: "FY2024-25" }));
    await waitFor(() => expect(screen.queryByRole("link", { name: tcs.name })).toBeNull());
    expect(screen.getByRole("link", { name: ril.name })).toBeInTheDocument();
    expect(inAddress("fy")).toBe("FY2024-25");
  });

  it("filters by extraction status from the address, once each row's status is known", async () => {
    server.use(list(ril, tcs, sun));
    setSearchParams("status=failed");
    renderWithQuery(<CompaniesPage />);
    expect(await screen.findByRole("link", { name: ril.name })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
    expect(screen.queryByRole("link", { name: tcs.name })).toBeNull();
    expect(screen.queryByRole("link", { name: sun.name })).toBeNull();
    expect(chip("Extraction: Failed")).toBeInTheDocument();
  });

  it("tells the reader which rows a status filter could not place", async () => {
    server.use(
      list(ril, tcs),
      http.get(`${V1}/companies/c-tcs/reports`, () => HttpResponse.json({ detail: "The server is busy." }, { status: 503 })),
    );
    setSearchParams("status=failed");
    renderWithQuery(<CompaniesPage />);
    expect(await screen.findByRole("link", { name: ril.name })).toBeInTheDocument();
    expect(await screen.findByText(/Extraction status did not load for 1 company/)).toBeInTheDocument();
  });

  it("offers Clear filters when nothing matches", async () => {
    server.use(list(tcs));
    setSearchParams("sector=Banking");
    renderWithQuery(<CompaniesPage />);
    expect(await screen.findByText("No companies match")).toBeInTheDocument();
    const clears = screen.getAllByRole("button", { name: "Clear filters" });
    await userEvent.click(clears[clears.length - 1]);
    expect(await screen.findByRole("link", { name: tcs.name })).toBeInTheDocument();
  });

  it("invites the first Company when there are none", async () => {
    server.use(list());
    renderWithQuery(<CompaniesPage />);
    expect(await screen.findByText("No companies yet")).toBeInTheDocument();
    const add = screen.getAllByRole("button", { name: "Add company" });
    await userEvent.click(add[add.length - 1]);
    expect(await screen.findByRole("dialog", { name: "Create company" })).toBeInTheDocument();
  });

  it("says what failed and retries", async () => {
    let fail = true;
    server.use(
      http.get(`${V1}/companies`, () =>
        fail
          ? HttpResponse.json({ detail: "The database is restarting." }, { status: 503 })
          : HttpResponse.json({ companies: [ril] }),
      ),
    );
    renderWithQuery(<CompaniesPage />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Companies did not load");
    expect(alert).toHaveTextContent("The database is restarting.");
    fail = false;
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: ril.name })).toBeInTheDocument();
  });

  it("previews a Company beside the list on a click, kept in the address, and Escape closes it", async () => {
    server.use(
      list(ril, tcs),
      http.get(`${V1}/companies/c-tcs/financial-history`, () =>
        HttpResponse.json(
          history([
            {
              concept: "RFOGRS",
              cells: [
                { fiscal_year: "FY2024-25", fact: fact("RFOGRS", "FY2024-25", "240893"), gap: null },
                { fiscal_year: "FY2025-26", fact: fact("RFOGRS", "FY2025-26", "255324"), gap: null },
              ],
            },
            { concept: "RFONET", cells: [] },
            { concept: "PBTR", cells: [{ fiscal_year: "FY2025-26", fact: null, gap: "not reported" }] },
            { concept: "PATR", cells: [{ fiscal_year: "FY2025-26", fact: fact("PATR", "FY2025-26", "48553"), gap: null }] },
          ]),
        ),
      ),
    );
    renderWithQuery(<CompaniesPage />);
    const row = await rowOf(tcs.name);
    await userEvent.click(within(row).getByText("IT services"));

    const sheet = await screen.findByRole("dialog", { name: tcs.name });
    expect(inAddress("preview")).toBe("c-tcs");
    expect(row).toHaveAttribute("aria-selected", "true");
    expect(within(sheet).getByRole("link", { name: "Open company" })).toHaveAttribute("href", "/companies/c-tcs");
    expect(within(sheet).getByRole("link", { name: "Research" })).toHaveAttribute("href", "/research?company=c-tcs");
    // Key facts: every identifier, copyable.
    expect(await within(sheet).findByText("INE467B01029")).toBeInTheDocument();
    expect(within(sheet).getByRole("button", { name: "Copy ISIN" })).toBeInTheDocument();
    expect(within(sheet).getByText("Tata Consultancy")).toBeInTheDocument();
    // Filings, each with how far it has been read.
    expect(await within(sheet).findByRole("link", { name: "tcs-2026.pdf" })).toHaveAttribute(
      "href",
      "/companies/c-tcs/reports/t1",
    );
    // Latest figures: the newest year that reports each, with year and unit.
    const revenue = (await within(sheet).findByText(/Revenue from operations/)).closest("div")!;
    expect(revenue).toHaveTextContent("FY2025-26");
    expect(revenue).toHaveTextContent("₹2,55,324 Cr");
    expect(within(sheet).getByText(/Profit after tax/).closest("div")).toHaveTextContent("₹48,553 Cr");
    expect(within(sheet).queryByText(/Profit before tax/)).toBeNull();

    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(inAddress("preview")).toBeNull();
  });

  it("opens the preview named in the address, and leaves out figures a Company does not have", async () => {
    server.use(list(ril, tcs));
    setSearchParams("preview=c-ril");
    renderWithQuery(<CompaniesPage />);
    const sheet = await screen.findByRole("dialog", { name: ril.name });
    expect(await within(sheet).findByRole("link", { name: "ril-2023.pdf" })).toBeInTheDocument();
    expect(within(sheet).getByText(/1 of 3 filings extracted, 1 in progress, 1 failed \(at ocr\)/)).toBeInTheDocument();
    await waitFor(() => expect(within(sheet).queryByText("Latest figures")).toBeNull());
  });

  it("opens the Company on Enter, and previews it on Space", async () => {
    server.use(list(ril, tcs));
    renderWithQuery(<CompaniesPage />);
    const row = await rowOf(ril.name);
    row.focus();
    await userEvent.keyboard("j");
    expect(await rowOf(tcs.name)).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(router.push).toHaveBeenCalledWith("/companies/c-tcs");
    await userEvent.keyboard(" ");
    expect(await screen.findByRole("dialog", { name: tcs.name })).toBeInTheDocument();
  });

  it("offers Open, Research and Upload filing on a row", async () => {
    server.use(list(ril));
    renderWithQuery(<CompaniesPage />);
    const actions = within(await screen.findByRole("group", { name: `Actions for ${ril.name}` }));
    expect(actions.getByRole("link", { name: `Open ${ril.name}` })).toHaveAttribute("href", "/companies/c-ril");
    expect(actions.getByRole("link", { name: `Research ${ril.name}` })).toHaveAttribute("href", "/research?company=c-ril");
    await userEvent.click(actions.getByRole("button", { name: `Upload a filing for ${ril.name}` }));
    expect(await screen.findByRole("dialog", { name: "Add filing" })).toBeInTheDocument();
  });
});
