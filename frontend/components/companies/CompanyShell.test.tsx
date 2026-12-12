import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server, setPathname } from "@/test/setup";
import { CompanyShell } from "./CompanyShell";

const company = { id: "c1", cin: "L22210MH1995PLC084781", name: "Tata Consultancy Services Limited", sector: "IT services" };

beforeEach(() => {
  server.use(
    http.get(`${V1}/companies/c1`, () => HttpResponse.json(company)),
    http.get(`${V1}/companies/c1/identifiers`, () =>
      HttpResponse.json({
        identifiers: [
          { id: "i1", type: "nse_symbol", value: "TCS" },
          { id: "i2", type: "bse_code", value: "532540" },
          { id: "i3", type: "isin", value: "INE467B01029" },
          { id: "i4", type: "alias", value: "Tata Consultancy" },
        ],
      }),
    ),
    http.get(`${V1}/workspaces`, () =>
      HttpResponse.json({ workspaces: [{ id: "w1", name: "IT services peers" }, { id: "w2", name: "Banks" }] }),
    ),
    http.get(`${V1}/workspaces/w1`, () =>
      HttpResponse.json({ id: "w1", name: "IT services peers", companies: [{ id: "c1", cin: company.cin, name: company.name }] }),
    ),
    http.get(`${V1}/workspaces/w2`, () => HttpResponse.json({ id: "w2", name: "Banks", companies: [] })),
    http.get(`${V1}/extraction-schemas`, () => HttpResponse.json({ schemas: [] })),
  );
});

const mount = (path = "/companies/c1") => {
  setPathname(path);
  return renderWithQuery(
    <CompanyShell companyId="c1">
      <p>tab content</p>
    </CompanyShell>,
  );
};

describe("CompanyShell", () => {
  it("says who the Company is: name, exchange codes, CIN, ISIN, sector and its workspaces", async () => {
    mount();
    expect(await screen.findByRole("heading", { level: 1, name: company.name })).toBeInTheDocument();
    const header = screen.getByRole("banner");
    expect(await within(header).findByText("TCS")).toBeInTheDocument();
    expect(within(header).getByText("532540")).toBeInTheDocument();
    expect(within(header).getByText(company.cin)).toBeInTheDocument();
    expect(within(header).getByText("INE467B01029")).toBeInTheDocument();
    expect(within(header).getByText("IT services")).toBeInTheDocument();
    expect(within(header).getByText("Tata Consultancy")).toBeInTheDocument();
    // Only the workspace it is actually in.
    expect(await within(header).findByRole("link", { name: "IT services peers" })).toHaveAttribute(
      "href",
      "/companies?workspace=w1",
    );
    expect(within(header).queryByText("Banks")).toBeNull();
    // Each identifier can be copied.
    for (const name of ["Copy CIN", "Copy ISIN", "Copy NSE code", "Copy BSE code"]) {
      expect(within(header).getByRole("button", { name })).toBeInTheDocument();
    }
  });

  it("has the five tabs, each at its own address, with the current one marked", async () => {
    mount("/companies/c1/financials");
    const tabs = within(screen.getByRole("navigation", { name: "Company sections" })).getAllByRole("link");
    expect(tabs.map((t) => [t.textContent, t.getAttribute("href")])).toEqual([
      ["Overview", "/companies/c1"],
      ["Reports", "/companies/c1/reports"],
      ["Financials", "/companies/c1/financials"],
      ["Research", "/companies/c1/research"],
      ["Activity", "/companies/c1/activity"],
    ]);
    expect(tabs.filter((t) => t.getAttribute("aria-current") === "page").map((t) => t.textContent)).toEqual(["Financials"]);
  });

  it("keeps Research reports under the Research tab", () => {
    mount("/companies/c1/research-reports");
    expect(screen.getByRole("link", { name: "Research" })).toHaveAttribute("aria-current", "page");
  });

  it("starts research scoped to the Company, and opens the upload drawer from any tab", async () => {
    mount("/companies/c1/activity");
    expect(await screen.findByRole("link", { name: "New research" })).toHaveAttribute("href", "/research?company=c1");
    await userEvent.click(screen.getByRole("button", { name: "Upload report" }));
    expect(screen.getByRole("dialog", { name: "Add filing" })).toBeInTheDocument();
  });

  it("edits the Company and reaches its extraction results from the More actions menu", async () => {
    mount();
    await userEvent.click(await screen.findByRole("button", { name: "More actions" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Extraction results" }));
    expect(router.push).toHaveBeenCalledWith("/schemas");
    await userEvent.click(screen.getByRole("button", { name: "More actions" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Edit company" }));
    expect(within(screen.getByRole("dialog", { name: "Edit company" })).getByLabelText("Name")).toHaveValue(company.name);
  });

  it("says so, with a retry, when the Company does not load", async () => {
    let calls = 0;
    server.use(
      http.get(`${V1}/companies/c1`, () => {
        calls += 1;
        return calls === 1 ? HttpResponse.json({ detail: "company c1 not found" }, { status: 404 }) : HttpResponse.json(company);
      }),
    );
    mount();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("company c1 not found");
    // The tabs stay, so the reader is not stranded.
    expect(screen.getByRole("navigation", { name: "Company sections" })).toBeInTheDocument();
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { level: 1, name: company.name })).toBeInTheDocument();
  });

  it("steps aside for a Report opened in the viewer, which fills the height itself", () => {
    mount("/companies/c1/reports/d26");
    expect(screen.getByText("tab content")).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Company sections" })).toBeNull();
  });
});
