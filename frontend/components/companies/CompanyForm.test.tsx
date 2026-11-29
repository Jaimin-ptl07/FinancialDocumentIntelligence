import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server } from "@/test/setup";
import { CreateCompanyButton, EditCompanyDialog } from "./CompanyForm";

const company = { id: "c9", cin: "L17110MH1973PLC019786", name: "Reliance Industries Limited", sector: null };

describe("Create company", () => {
  it("checks the CIN, sends name, CIN, aliases and sector, and opens the new Company", async () => {
    const bodies: unknown[] = [];
    server.use(
      http.post(`${V1}/companies`, async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json({ ...company, sector: "Oil & gas" }, { status: 201 });
      }),
    );
    renderWithQuery(<CreateCompanyButton />);
    await userEvent.click(screen.getByRole("button", { name: "Create company" }));
    const dialog = screen.getByRole("dialog", { name: "Create company" });

    await userEvent.type(within(dialog).getByLabelText("Name"), "Reliance Industries Limited");
    await userEvent.type(within(dialog).getByLabelText("CIN"), "L1234");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create company" }));
    expect(within(dialog).getByText(/A CIN is 21 characters/)).toBeInTheDocument();
    expect(bodies).toEqual([]);

    await userEvent.clear(within(dialog).getByLabelText("CIN"));
    await userEvent.type(within(dialog).getByLabelText("CIN"), "l17110mh1973plc019786");
    await userEvent.type(within(dialog).getByLabelText("Aliases"), "RIL, Reliance, RIL");
    await userEvent.type(within(dialog).getByLabelText("Sector"), "Oil & gas");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create company" }));

    await waitFor(() =>
      expect(bodies).toEqual([
        { name: "Reliance Industries Limited", cin: "L17110MH1973PLC019786", sector: "Oil & gas", aliases: ["RIL", "Reliance"] },
      ]),
    );
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/companies/c9"));
    // Typing four fields character by character is slow under a loaded run.
  }, 15_000);

  it("says why the backend refused it", async () => {
    server.use(
      http.post(`${V1}/companies`, () =>
        HttpResponse.json({ detail: "a Company with CIN L17110MH1973PLC019786 already exists" }, { status: 409 }),
      ),
    );
    renderWithQuery(<CreateCompanyButton />);
    await userEvent.click(screen.getByRole("button", { name: "Create company" }));
    const dialog = screen.getByRole("dialog", { name: "Create company" });
    await userEvent.type(within(dialog).getByLabelText("Name"), "Reliance");
    await userEvent.type(within(dialog).getByLabelText("CIN"), company.cin);
    await userEvent.click(within(dialog).getByRole("button", { name: "Create company" }));
    expect(await within(dialog).findByText(/already exists/)).toBeInTheDocument();
  });
});

describe("Edit company", () => {
  it("clears the sector when it is emptied", async () => {
    const bodies: unknown[] = [];
    server.use(
      http.patch(`${V1}/companies/c9`, async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json(company);
      }),
    );
    renderWithQuery(<EditCompanyDialog company={{ ...company, sector: "Oil & gas" }} onClose={() => {}} />);
    await userEvent.clear(screen.getByLabelText("Sector"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(bodies).toEqual([{ name: company.name, cin: company.cin, sector: null }]),
    );
  });
});
