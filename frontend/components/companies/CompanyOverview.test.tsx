import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setNumberPreferences } from "@/lib/preferences";
import { history, metricResult } from "@/test/companyFixtures";
import { companyReport, processingIn } from "@/test/fixtures";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { CompanyOverview } from "./CompanyOverview";
import { FilingUploadsProvider } from "./FilingUploads";

vi.mock("@/components/evidence/EvidencePanel", () => ({
  EvidencePanel: ({ target }: { target: { evidence_id: string | null; label?: string | null } | null }) => (
    <p data-testid="evidence">{target ? `${target.label} from ${target.evidence_id}` : "nothing"}</p>
  ),
}));

type Figures = Parameters<typeof history>[0];

const FIGURES: Figures = {
  RFOGRS: { "FY2023-24": 225458, "FY2024-25": 240893, "FY2025-26": 255324 },
  RFONET: { "FY2023-24": null, "FY2024-25": null, "FY2025-26": null },
  PATR: { "FY2023-24": 46099, "FY2024-25": 48797, "FY2025-26": 48553 },
};

interface World {
  reports?: ReturnType<typeof companyReport>[];
  consolidated?: Figures;
  standalone?: Figures;
  margins?: Record<string, ReturnType<typeof metricResult>[]>;
  conversations?: { conversation_id: string; title: string; updated_at: string }[];
}

const calculated: { metric: string; basis: string; fiscal_years: string[] }[] = [];

function world(w: World = {}) {
  calculated.length = 0;
  server.use(
    http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: w.reports ?? [companyReport({})] })),
    http.get(`${V1}/companies/c1/financial-history`, ({ request }) => {
      const basis = new URL(request.url).searchParams.get("basis");
      return HttpResponse.json(
        basis === "standalone" ? history(w.standalone ?? {}, "standalone") : history(w.consolidated ?? FIGURES),
      );
    }),
    http.post(`${V1}/analytics/calculate`, async ({ request }) => {
      const body = (await request.json()) as { metric: string; basis: string; fiscal_years: string[] };
      calculated.push(body);
      return HttpResponse.json({ results: (w.margins ?? {})[body.metric] ?? [] });
    }),
    http.get(`${V1}/conversations`, () =>
      HttpResponse.json({
        conversations: (w.conversations ?? []).map((c) => ({
          ...c, company_id: "c1", company_ids: ["c1"], messages: 2, created_at: c.updated_at,
        })),
        next_cursor: null,
      }),
    ),
  );
}

const mount = () =>
  renderWithQuery(
    <FilingUploadsProvider companyId="c1">
      <CompanyOverview companyId="c1" />
    </FilingUploadsProvider>,
  );

const card = (name: string) => within(screen.getByRole("region", { name }));

beforeEach(() => setNumberPreferences({ scale: "crore", negatives: "parentheses" }));

describe("CompanyOverview", () => {
  it("shows revenue and profit for the newest year, each against the year before, with trend and source", async () => {
    world();
    mount();
    const revenue = card("Revenue from operations");
    expect(await revenue.findByText("2,55,324")).toBeInTheDocument();
    expect(revenue.getByText("₹ Cr")).toBeInTheDocument();
    expect(revenue.getByText("FY2025-26")).toBeInTheDocument();
    expect(revenue.getByText("+6.0%")).toBeInTheDocument();
    expect(revenue.getByText("vs FY2024-25")).toBeInTheDocument();
    expect(revenue.getByRole("img", { name: /Revenue from operations: up from FY2023-24 to FY2025-26, 3 years/ })).toBeInTheDocument();

    const profit = card("Profit after tax");
    expect(profit.getByText("48,553")).toBeInTheDocument();
    expect(profit.getByText("−0.5%")).toBeInTheDocument();

    await userEvent.click(revenue.getByRole("button", { name: "Show Revenue from operations, FY2025-26 on its page" }));
    expect(within(screen.getByRole("dialog", { name: "Evidence" })).getByTestId("evidence")).toHaveTextContent(
      "Revenue from operations, FY2025-26 from ev-RFOGRS-FY2025-26",
    );
  });

  it("takes the margins from the backend's own Metrics, in percentage points year on year", async () => {
    world({
      margins: {
        pat_margin: [
          metricResult({ fiscal_year: "FY2024-25", value: "20.26" }),
          metricResult({ fiscal_year: "FY2025-26", value: "19.02" }),
        ],
        ebitda_margin: [
          metricResult({
            metric: "ebitda_margin", fiscal_year: "FY2025-26", status: "missing_input", value: null,
            reasons: ["depreciation is not reported for FY2025-26"],
          }),
        ],
      },
    });
    mount();
    const pat = card("PAT margin");
    expect(await pat.findByText("19.0")).toBeInTheDocument();
    expect(pat.getByText("%")).toBeInTheDocument();
    expect(pat.getByText("−1.2 pp")).toBeInTheDocument();
    expect(pat.getByText("PAT ÷ revenue")).toBeInTheDocument();
    // No EBITDA margin without all its inputs: the reason, never a number.
    expect(
      await card("EBITDA margin").findByText("Not calculated (EBITDA ÷ revenue): depreciation is not reported for FY2025-26"),
    ).toBeInTheDocument();
    expect(calculated.map((c) => c.metric).sort()).toEqual(["ebitda_margin", "pat_margin"]);
    expect(calculated[0].fiscal_years).toEqual(["FY2023-24", "FY2024-25", "FY2025-26"]);
  });

  it("claims no change across a missing year, and says when a figure is not reported", async () => {
    world({
      consolidated: {
        RFOGRS: { "FY2023-24": 225458, "FY2024-25": null, "FY2025-26": 255324 },
        RFONET: { "FY2023-24": null, "FY2024-25": null, "FY2025-26": null },
        PATR: { "FY2023-24": null, "FY2024-25": null, "FY2025-26": null },
      },
    });
    mount();
    const revenue = card("Revenue from operations");
    expect(await revenue.findByText("2,55,324")).toBeInTheDocument();
    expect(revenue.queryByText(/vs FY/)).toBeNull();
    expect(card("Profit after tax").getByText("Not reported in the reports read so far")).toBeInTheDocument();
  });

  it("says a figure is not extracted yet while a Report is still being processed", async () => {
    world({
      reports: [companyReport({ processing: processingIn("processing") })],
      consolidated: { RFOGRS: {}, RFONET: {}, PATR: {} },
    });
    mount();
    expect(
      await card("Revenue from operations").findByText("Not extracted yet: a report is still being processed"),
    ).toBeInTheDocument();
    expect(card("Latest reports").getByText("Reading sections: 412 of 1,040")).toBeInTheDocument();
  });

  it("keeps the latest Reports when a later request fails, and says so", async () => {
    world({ consolidated: { RFOGRS: {}, RFONET: {}, PATR: {} } });
    const { client } = mount();
    expect(await card("Latest reports").findByText("Finished")).toBeInTheDocument();
    server.use(http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ detail: "down" }, { status: 503 })));
    await client.refetchQueries({ queryKey: ["company-reports", "c1"] });
    expect(await card("Latest reports").findByText(/may be out of date/)).toBeInTheDocument();
    expect(card("Latest reports").getByText("Finished")).toBeInTheDocument();
  });

  it("falls back to standalone figures for a Company that reports no consolidated ones, and says so", async () => {
    world({
      consolidated: { RFOGRS: { "FY2025-26": null }, RFONET: { "FY2025-26": null }, PATR: { "FY2025-26": null } },
      standalone: { RFOGRS: { "FY2025-26": 9120 }, RFONET: { "FY2025-26": null }, PATR: { "FY2025-26": 1034 } },
    });
    mount();
    expect(await card("Revenue from operations").findByText("9,120")).toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "Basis" })).getByRole("button", { name: "Standalone" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("lists the latest Reports and the recent Research", async () => {
    world({
      reports: [
        companyReport({ doc_id: "d25", filename: "acme-2025.pdf", fiscal_year: "FY2024-25" }),
        companyReport({ doc_id: "d26", filename: "acme-2026.pdf" }),
      ],
      conversations: [{ conversation_id: "v1", title: "How did margins move?", updated_at: "2026-12-10T10:00:00Z" }],
    });
    mount();
    const latest = card("Latest reports");
    const links = await latest.findAllByRole("link", { name: /acme/ });
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["/companies/c1/reports/d26", "/companies/c1/reports/d25"]);
    expect(latest.getByRole("link", { name: "All reports" })).toHaveAttribute("href", "/companies/c1/reports");
    expect(await card("Recent research").findByRole("link", { name: "How did margins move?" })).toHaveAttribute("href", "/research/v1");
  });

  it("invites research when there is none yet", async () => {
    world();
    mount();
    expect(await card("Recent research").findByRole("link", { name: "New research" })).toHaveAttribute("href", "/research?company=c1");
  });

  it("invites an upload, and nothing else, for a Company with no Reports", async () => {
    world({ reports: [] });
    mount();
    expect(await screen.findByText("No reports yet")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Revenue from operations" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Upload report" }));
    expect(screen.getByRole("dialog", { name: "Add filing" })).toBeInTheDocument();
  });

  it("says what failed and retries when the figures do not load", async () => {
    world();
    let calls = 0;
    server.use(
      http.get(`${V1}/companies/c1/financial-history`, () => {
        calls += 1;
        return calls === 1
          ? HttpResponse.json({ detail: "facts are being rebuilt" }, { status: 503 })
          : HttpResponse.json(history(FIGURES));
      }),
    );
    mount();
    const alert = await screen.findByText("The key figures did not load");
    await userEvent.click(within(alert.closest("[role=alert]") as HTMLElement).getByRole("button", { name: "Try again" }));
    expect(await card("Revenue from operations").findByText("2,55,324")).toBeInTheDocument();
  });
});
