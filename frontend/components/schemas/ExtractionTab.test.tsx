import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { ToastProvider } from "@/components/ui";
import { router, server, setSearchParams } from "@/test/setup";
import { companyReport, comparison, draftRun, results, run, value } from "@/test/extractionFixtures";
import { draft, field, standard, summary } from "@/test/schemaFixtures";
import { ExtractionRedirect } from "@/components/extraction/CompanyExtraction";
import { ExtractionTab } from "./ExtractionTab";
import { SchemaWorkspace } from "./SchemaWorkspace";

const companies = {
  companies: [
    { id: "c1", cin: "L1", name: "Acme Ltd", report_count: 2, latest_fiscal_year: "FY2024-25", last_activity_at: null, sector: null },
    { id: "c2", cin: "L2", name: "Beta Ltd", report_count: 1, latest_fiscal_year: "FY2024-25", last_activity_at: null, sector: null },
  ],
};

function api(runs = [run("run-published")], table = results()) {
  server.use(
    http.get(`${V1}/extractions`, () => HttpResponse.json({ runs })),
    http.get(`${V1}/extractions/:id/results`, () => HttpResponse.json(table)),
    http.get(`${V1}/extraction-schemas/s1/versions`, () => HttpResponse.json({ versions: [
      { version: 2, definition_hash: "h2", field_count: 2, notes: "", published_by: "u1", published_by_email: null, published_at: "2026-11-02T00:00:00Z", source_version: null },
      { version: 1, definition_hash: "h1", field_count: 2, notes: "", published_by: "u1", published_by_email: null, published_at: "2026-11-01T00:00:00Z", source_version: null },
    ] })),
    http.get(`${V1}/companies`, () => HttpResponse.json(companies)),
    http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: [
      companyReport("d1", "FY2024-25"), companyReport("d0", "FY2023-24"),
      companyReport("dx", "FY2022-23", { processing_status: "processing" }),
    ] })),
    http.get(`${V1}/companies/c1`, () => HttpResponse.json({ id: "c1", cin: "L1", name: "Acme Ltd", sector: null })),
  );
}

const schema = () => summary({ latest_version: 2 });

/** The tab reports a retry with a toast, so it needs the app's provider. */
const renderTab = (ui: React.ReactElement) => renderWithQuery(<ToastProvider>{ui}</ToastProvider>);

describe("Extraction tab: running a schema", () => {
  it("runs the latest published version by default and previews the plan before starting", async () => {
    const bodies: Record<string, unknown>[] = [];
    api();
    server.use(
      http.post(`${V1}/extractions/plan`, async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        bodies.push(body);
        return HttpResponse.json({ schema_id: "s1", version: 2, is_draft: false, to_extract: 3, summary: { missing: 3 },
          cells: [{ doc_id: "d1", field_id: "f1", action: "extract", reason: "missing" }] });
      }),
      http.post(`${V1}/extractions`, async ({ request }) => {
        bodies.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json({ run_id: "run-new", job_id: "j", correlation_id: "c", status: "queued" }, { status: 202 });
      }),
    );
    renderTab(<ExtractionTab schema={schema()} companyId="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: "New run" }));
    const panel = screen.getByRole("region", { name: "Run extraction" });
    const pick = within(panel).getByLabelText("Run");
    await waitFor(() => expect(within(pick).getByRole("option", { name: "Latest published (v2)" })).toBeInTheDocument());
    expect(pick).toHaveValue("latest");
    expect(within(pick).getByRole("option", { name: "v1" })).toBeInTheDocument();
    expect(within(pick).getByRole("option", { name: "Current draft (dry run)" })).toBeInTheDocument();
    expect(within(panel).queryByTestId("draft-run-note")).toBeNull();

    // The Company link preselected Acme; its ready filings are grouped by year.
    expect(within(panel).getByRole("checkbox", { name: "Acme Ltd" })).toBeChecked();
    const filings = await within(panel).findByRole("group", { name: "Filings of Acme Ltd" });
    expect(within(filings).getByText("FY2024-25")).toBeInTheDocument();
    expect(within(filings).getByText("FY2023-24")).toBeInTheDocument();
    expect(within(filings).queryByText("FY2022-23")).toBeNull();
    expect(within(panel).getByRole("button", { name: "Start run" })).toBeDisabled();
    await userEvent.click(within(filings).getByRole("checkbox", { name: /FY2024-25/ }));
    await userEvent.click(within(panel).getByRole("button", { name: "Check what it will read" }));
    expect(await within(panel).findByRole("status", { name: "Plan" })).toHaveTextContent("3 values will be read (and cost)");
    await userEvent.click(within(panel).getByRole("button", { name: "Start run" }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[0]).toMatchObject({ schema_id: "s1", version: null, use_draft: false, report_ids: ["d1"] });
    expect(bodies[1]).toEqual(bodies[0]);
  });

  it("starts a run of the latest version anew once another is published, though no answer came", async () => {
    const keys: (string | null)[] = [];
    api();
    server.use(
      http.post(`${V1}/extractions/plan`, () => HttpResponse.json({ schema_id: "s1", version: 2, is_draft: false,
        to_extract: 1, summary: {}, cells: [] })),
      http.post(`${V1}/extractions`, ({ request }) => {
        keys.push(request.headers.get("idempotency-key"));
        return HttpResponse.error();
      }),
    );
    const { client } = renderTab(<ExtractionTab schema={schema()} companyId="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: "New run" }));
    await userEvent.click(await screen.findByRole("checkbox", { name: /FY2024-25/ }));
    await userEvent.click(screen.getByRole("button", { name: "Check what it will read" }));
    await screen.findByRole("status", { name: "Plan" });
    const press = async (times: number) => {
      await userEvent.click(screen.getByRole("button", { name: "Start run" }));
      await waitFor(() => expect(keys).toHaveLength(times));
      await waitFor(() => expect(screen.getByRole("button", { name: "Start run" })).toBeEnabled());
    };
    await press(1);
    await press(2);
    expect(keys[1]).toBe(keys[0]);
    client.setQueryData(["schema-versions", "s1"], { versions: [{ version: 3 }, { version: 2 }] });
    await screen.findByRole("option", { name: "Latest published (v3)" });
    await press(3);
    expect(keys[2]).not.toBe(keys[0]);
  });

  it("labels a draft run as a dry run, and can pin an earlier version", async () => {
    const bodies: Record<string, unknown>[] = [];
    api();
    server.use(http.post(`${V1}/extractions/plan`, async ({ request }) => {
      bodies.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ schema_id: "s1", version: null, is_draft: true, to_extract: 1, summary: {}, cells: [] });
    }));
    renderTab(<ExtractionTab schema={schema()} companyId="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: "New run" }));
    const panel = screen.getByRole("region", { name: "Run extraction" });
    const filings = await within(panel).findByRole("group", { name: "Filings of Acme Ltd" });
    await userEvent.click(within(filings).getByRole("checkbox", { name: /FY2024-25/ }));
    await waitFor(() => expect(within(panel).getByRole("option", { name: "v1" })).toBeInTheDocument());

    await userEvent.selectOptions(within(panel).getByLabelText("Run"), "draft");
    expect(within(panel).getByTestId("draft-run-note")).toHaveTextContent("never used as FDI's values");
    expect(within(panel).getByRole("button", { name: "Start dry run" })).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Check what it will read" }));
    expect(await within(panel).findByRole("status", { name: "Plan" })).toHaveTextContent("Dry run");

    await userEvent.selectOptions(within(panel).getByLabelText("Run"), "1");
    await userEvent.click(within(panel).getByRole("button", { name: "Check what it will read" }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[0]).toMatchObject({ version: null, use_draft: true });
    expect(bodies[1]).toMatchObject({ version: 1, use_draft: false });
  });

  it("offers no draft to a schema the caller does not own", async () => {
    api();
    renderTab(<ExtractionTab schema={{ ...standard(), id: "s1", latest_version: 2 }} />);
    await userEvent.click(await screen.findByRole("button", { name: "New run" }));
    const pick = screen.getByLabelText("Run");
    await waitFor(() => expect(within(pick).getByRole("option", { name: "Latest published (v2)" })).toBeInTheDocument());
    expect(within(pick).queryByRole("option", { name: "Current draft (dry run)" })).toBeNull();
  });
});

describe("Extraction tab: runs and results", () => {
  it("lists runs with version, progress, who and the filled / missing / low-confidence counts", async () => {
    api([
      draftRun("run-draft-1", { status: "running", finished_at: null, duration_seconds: null,
        reports: [{ doc_id: "d1", status: "succeeded", counts: {}, error: null }, { doc_id: "d2", status: "running", counts: {}, error: null }],
        summary: { filled: 1, missing: 0, low_confidence: 0, reports: 2, reports_done: 1 } }),
      run("run-pub-12"),
    ]);
    renderTab(<ExtractionTab schema={schema()} />);
    const table = await screen.findByRole("table", { name: "Extraction runs of this schema" });
    await within(table).findByText("Draft (rev 9)");
    const rows = within(table).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("Draft (rev 9)");
    expect(rows[1]).toHaveTextContent("1/2 filings");
    expect(within(rows[1]).getByRole("progressbar")).toHaveAttribute("value", "1");
    expect(rows[2]).toHaveTextContent("v1");
    expect(rows[2]).toHaveTextContent("me@example.test");
    expect(rows[2]).toHaveTextContent("1 min 5 s");
    const cells = within(rows[2]).getAllByRole("cell").map((c) => c.textContent);
    // The last cell holds the row's actions (none for a finished run).
    expect(cells.slice(-4, -1)).toEqual(["2", "1", "1"]);
    // Every run has a status in words and a progress bar, finished ones too.
    expect(rows[1]).toHaveTextContent("Running");
    expect(rows[2]).toHaveTextContent("Finished");
    expect(within(rows[2]).getByRole("progressbar")).toHaveAttribute("value", "1");
    // Nothing failed, so nothing offers a retry or an explanation.
    expect(within(table).queryByRole("button", { name: /^Retry run/ })).toBeNull();
    expect(within(table).queryByRole("button", { name: /^Why run/ })).toBeNull();
  });

  const failedRun = () =>
    run("run-fail-1", {
      status: "partial", counts: { extracted: 4, failed: 3 }, error: null,
      reports: [
        { doc_id: "d1", status: "succeeded", counts: {}, error: null },
        { doc_id: "d2", status: "failed", counts: { failed: 3 }, error: "The model timed out after 3 attempts while reading the cash flow statement." },
      ],
      summary: { filled: 4, missing: 3, low_confidence: 0, reports: 2, reports_done: 2 },
    });

  it("explains a failed run in place: which filings failed and what the server said", async () => {
    api([failedRun(), run("run-pub-12")]);
    renderTab(<ExtractionTab schema={schema()} />);
    const table = await screen.findByRole("table", { name: "Extraction runs of this schema" });
    const why = await within(table).findByRole("button", { name: "Why run run-fail failed" });
    expect(why).toHaveAttribute("aria-expanded", "false");
    expect(within(table).getByText("Partly failed")).toBeInTheDocument();
    await userEvent.click(why);
    expect(why).toHaveAttribute("aria-expanded", "true");
    const detail = within(table).getByRole("region", { name: "Why run run-fail failed" });
    expect(detail).toHaveTextContent("1 of 2 filings had a problem, and 3 values could not be read.");
    const filings = within(detail).getByRole("list", { name: "Filings that failed" });
    // The filing is named by its year and document key once the results are in.
    expect(await within(filings).findByText("FY2024-25, other-2025")).toBeInTheDocument();
    expect(filings).toHaveTextContent("The model timed out after 3 attempts while reading the cash flow statement.");
    expect(within(detail).getByRole("button", { name: "Retry failed reads" })).toBeInTheDocument();
    await userEvent.click(why);
    expect(within(table).queryByRole("region", { name: "Why run run-fail failed" })).toBeNull();
  });

  it("retries a failed run, shows the new run and says so in a toast", async () => {
    const retried: string[] = [];
    let listed = 0;
    api([failedRun()]);
    server.use(
      http.get(`${V1}/extractions`, () => {
        listed += 1;
        return HttpResponse.json({ runs: retried.length ? [run("run-retry-9", { status: "queued", retry_of: "run-fail-1" }), failedRun()] : [failedRun()] });
      }),
      http.post(`${V1}/extractions/:id/retry`, ({ params }) => {
        retried.push(String(params.id));
        return HttpResponse.json({ run_id: "run-retry-9", job_id: "j", correlation_id: "c", status: "queued" }, { status: 202 });
      }),
    );
    renderTab(<ExtractionTab schema={schema()} />);
    await userEvent.click(await screen.findByRole("button", { name: "Retry run run-fail" }));
    await waitFor(() => expect(retried).toEqual(["run-fail-1"]));
    expect(await screen.findByRole("status")).toHaveTextContent("Retry started");
    // The run list is read again, and the new run is the one on show.
    await waitFor(() => expect(listed).toBeGreaterThan(1));
    expect(await screen.findByRole("button", { name: "Show results of run run-retr" })).toHaveAttribute("aria-pressed", "true");
  });

  it("says so when there is nothing to retry", async () => {
    api([failedRun()]);
    server.use(http.post(`${V1}/extractions/:id/retry`, () =>
      HttpResponse.json({ detail: "This run has no failed read to retry." }, { status: 409 })));
    renderTab(<ExtractionTab schema={schema()} />);
    await userEvent.click(await screen.findByRole("button", { name: "Why run run-fail failed" }));
    await userEvent.click(screen.getByRole("button", { name: "Retry failed reads" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Nothing to retry");
    expect(alert).toHaveTextContent("This run has no failed read to retry.");
    expect(alert).not.toHaveTextContent("/api/v1");
  });

  it("offers one action when the schema has never run, and a retry when the runs do not load", async () => {
    api([]);
    const { unmount } = renderTab(<ExtractionTab schema={schema()} />);
    expect(await screen.findByText("No runs yet")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start the first run" }));
    expect(screen.getByRole("region", { name: "Run extraction" })).toBeInTheDocument();
    unmount();

    let calls = 0;
    server.use(http.get(`${V1}/extractions`, () => {
      calls += 1;
      return calls === 1 ? HttpResponse.json({ detail: "The database is not reachable." }, { status: 500 }) : HttpResponse.json({ runs: [run("run-pub-12")] });
    }));
    renderTab(<ExtractionTab schema={schema()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Extraction runs of this schema did not load");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: "Show results of run run-pub-" })).toBeInTheDocument();
  });

  it("shows a published run's results as Fields by filing and reviews a value in place", async () => {
    const reviews: unknown[] = [];
    api();
    server.use(http.post(`${V1}/extracted-values/:id/review`, async ({ request, params }) => {
      reviews.push({ id: params.id, ...((await request.json()) as object) });
      return HttpResponse.json(value("f1", 1000, { status: "rejected", value: null }));
    }));
    renderTab(<ExtractionTab schema={schema()} />);
    const grid = await screen.findByRole("table", { name: "Extracted values: Fields by filing" });
    expect(within(grid).getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "Field", "FY2024-25acme-2025", "FY2024-25other-2025",
    ]);
    expect(within(grid).getByRole("rowheader", { name: /Revenue/ })).toBeInTheDocument();
    expect(within(grid).getByRole("button", { name: "Show Revenue, FY2024-25 acme-2025 on its page" })).toBeInTheDocument();
    // A confident value can still be reviewed from the grid.
    expect(within(grid).getAllByRole("button", { name: /^Accept Auditor/ })).toHaveLength(2);
    await userEvent.click(within(grid).getByRole("button", { name: "Reject Revenue, FY2024-25 acme-2025" }));
    await waitFor(() => expect(reviews).toEqual([{ id: "read-f1", action: "rejected", note: "" }]));
    expect(screen.queryByText(/dry run: its values are never used/)).toBeNull();
  });

  it("never offers review on a draft run's values, and says why", async () => {
    api([draftRun("run-draft-1")], results({ is_draft: true, version: null }));
    renderTab(<ExtractionTab schema={schema()} />);
    const section = await screen.findByRole("region", { name: "Results" });
    expect(within(section).getByText("Dry run")).toBeInTheDocument();
    expect(await within(section).findByRole("note")).toHaveTextContent("cannot be accepted, corrected or rejected");
    await within(section).findByRole("table", { name: "Extracted values: Fields by filing" });
    expect(within(section).queryByRole("button", { name: /^(Accept|Correct|Reject) / })).toBeNull();
  });

  it("narrows the grid to the Company it was opened for", async () => {
    api();
    renderTab(<ExtractionTab schema={schema()} companyId="c1" onClearCompany={vi.fn()} />);
    const grid = await screen.findByRole("table", { name: "Extracted values: Fields by filing" });
    expect(within(grid).getAllByRole("columnheader")).toHaveLength(2);
    expect(await screen.findByText(/Showing only Acme Ltd's filings/)).toBeInTheDocument();
  });

  describe("export", () => {
    const created: Blob[] = [];
    beforeEach(() => {
      URL.createObjectURL = vi.fn((b: Blob) => { created.push(b); return "blob:x"; }) as typeof URL.createObjectURL;
      URL.revokeObjectURL = vi.fn();
    });
    afterEach(() => { created.length = 0; });

    it("downloads the selected run as CSV or XLSX", async () => {
      const asked: string[] = [];
      api();
      server.use(http.get(`${V1}/extractions/:id/export`, ({ request, params }) => {
        const format = new URL(request.url).searchParams.get("format") ?? "";
        asked.push(`${String(params.id)}:${format}`);
        return new HttpResponse("report_id\nd1\n", {
          headers: { "content-type": "text/csv", "content-disposition": `attachment; filename="extraction-${String(params.id)}.${format}"` },
        });
      }));
      const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
      renderTab(<ExtractionTab schema={schema()} />);
      await userEvent.click(await screen.findByRole("button", { name: "Export CSV" }));
      await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
      await userEvent.click(screen.getByRole("button", { name: "Export XLSX" }));
      await waitFor(() => expect(click).toHaveBeenCalledTimes(2));
      expect(asked).toEqual(["run-published:csv", "run-published:xlsx"]);
      expect(created).toHaveLength(2);
      click.mockRestore();
    });
  });
});

describe("Extraction tab: comparing runs", () => {
  it("compares the selected run with the previous one, filterable to changed / new / lost", async () => {
    const asked: string[] = [];
    api([draftRun("run-b"), run("run-a")]);
    server.use(http.get(`${V1}/extractions/compare`, ({ request }) => {
      const q = new URL(request.url).searchParams;
      asked.push(`${q.get("run_a")}>${q.get("run_b")}`);
      return HttpResponse.json(comparison());
    }));
    renderTab(<ExtractionTab schema={schema()} />);
    const section = await screen.findByRole("region", { name: "Compare runs" });
    const summaryLine = await within(section).findByRole("status", { name: "Comparison summary" });
    expect(asked[0]).toBe("run-a>run-b");
    expect(summaryLine).toHaveTextContent("v1 → Draft (rev 9)");
    expect(summaryLine).toHaveTextContent("1 changed · 1 newly found · 1 lost · 1 unchanged");
    expect(summaryLine).toHaveTextContent("0 only in A, 1 only in B");

    // By default every difference shows; the unchanged Field does not.
    expect(within(section).getByTestId("compare-REV")).toHaveTextContent("Changed");
    expect(within(section).getByTestId("compare-REV")).toHaveTextContent("100 → 120");
    expect(within(section).getByTestId("compare-CAPEX")).toHaveTextContent("only in B");
    expect(within(section).getByTestId("compare-AUD")).toHaveTextContent("Lost");
    expect(within(section).queryByTestId("compare-OI")).toBeNull();

    const show = within(section).getByLabelText("Show");
    await userEvent.selectOptions(show, "new");
    expect(within(section).getByTestId("compare-CAPEX")).toBeInTheDocument();
    expect(within(section).queryByTestId("compare-REV")).toBeNull();
    await userEvent.selectOptions(show, "lost");
    expect(within(section).getByTestId("compare-AUD")).toBeInTheDocument();
    expect(within(section).queryByTestId("compare-CAPEX")).toBeNull();
    await userEvent.selectOptions(show, "changed");
    expect(within(section).getByTestId("compare-REV")).toBeInTheDocument();
    await userEvent.selectOptions(show, "all");
    expect(within(section).getByTestId("compare-OI")).toHaveTextContent("matched by tag");
  });

  it("asks for two finished runs before comparing", async () => {
    api([run("only-one")]);
    renderTab(<ExtractionTab schema={schema()} />);
    expect(await screen.findByText(/Two finished runs are needed to compare/)).toBeInTheDocument();
  });
});

describe("Extraction tab in the schema workspace", () => {
  it("opens from ?tab=extraction and keeps the editor mounted", async () => {
    setSearchParams("tab=extraction&company=c1");
    api();
    server.use(
      http.get(`${V1}/extraction-schemas/s1`, () => HttpResponse.json(summary({ latest_version: 2 }))),
      http.get(`${V1}/extraction-schemas/s1/draft`, () => HttpResponse.json(draft(4, [field("f1", "Revenue")]))),
    );
    renderTab(<SchemaWorkspace schemaId="s1" />);
    expect(await screen.findByRole("tab", { name: "Extraction" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByRole("region", { name: "Runs" })).toBeInTheDocument();
    const editor = document.querySelector('[role="tabpanel"][aria-label="Editor"]');
    expect(editor).not.toBeNull();
    expect(editor).toHaveAttribute("hidden");
    expect(editor?.childElementCount).toBeGreaterThan(0);
  });
});

describe("the old Company Extraction page", () => {
  it("redirects to the schema's Extraction tab, narrowed to the Company", async () => {
    server.use(http.get(`${V1}/extraction-schemas`, () => HttpResponse.json({ schemas: [standard()] })));
    renderTab(<ExtractionRedirect companyId="c1" />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/schemas/std?tab=extraction&company=c1"));
  });

  it("falls back to the schema list when nothing is published", async () => {
    server.use(http.get(`${V1}/extraction-schemas`, () => HttpResponse.json({ schemas: [] })));
    renderTab(<ExtractionRedirect companyId="c1" />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/schemas"));
  });
});
