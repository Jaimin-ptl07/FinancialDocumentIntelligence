import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { EMPTY_CONTEXT, type ScopeCompany, type ScopeContext, ScopePicker, messageContext, scopeLabel } from "./ScopePicker";

const COMPANIES = [
  { id: "c1", cin: "L1", name: "ACME" },
  { id: "c2", cin: "L2", name: "BETA" },
  { id: "c3", cin: "L3", name: "GAMMA" },
];

function Harness({ onChange }: { onChange?: (s: ScopeCompany[]) => void }) {
  const [scope, setScope] = useState<ScopeCompany[]>([]);
  return (
    <ScopePicker
      value={scope}
      onChange={(next) => {
        setScope(next);
        onChange?.(next);
      }}
    />
  );
}

describe("ScopePicker", () => {
  it("names the scope", () => {
    expect(scopeLabel([])).toBe("All companies");
    expect(scopeLabel([{ company_id: "c1", name: "ACME" }])).toBe("ACME");
    expect(scopeLabel([{ company_id: "c1", name: "ACME" }, { company_id: "c2", name: "BETA" }])).toBe("ACME + BETA");
    expect(
      scopeLabel([
        { company_id: "c1", name: "ACME" },
        { company_id: "c2", name: "BETA" },
        { company_id: "c3", name: "GAMMA" },
      ]),
    ).toBe("ACME + 2 more");
  });

  it("picks several companies, removes one, and widens back to all", async () => {
    const searched: (string | null)[] = [];
    server.use(
      http.get(`${V1}/companies`, ({ request }) => {
        const q = new URL(request.url).searchParams.get("q");
        searched.push(q);
        return HttpResponse.json({
          companies: COMPANIES.filter((c) => !q || c.name.toLowerCase().includes(q.toLowerCase())),
        });
      }),
    );
    const changes: ScopeCompany[][] = [];
    renderWithQuery(<Harness onChange={(s) => changes.push(s)} />);
    await userEvent.click(screen.getByRole("button", { name: /All companies/ }));
    const dialog = screen.getByRole("dialog", { name: "Research scope" });
    await userEvent.click(await within(dialog).findByLabelText("ACME"));
    await userEvent.click(within(dialog).getByLabelText("BETA"));
    expect(changes.at(-1)?.map((c) => c.company_id)).toEqual(["c1", "c2"]);
    expect(screen.getByRole("button", { name: /ACME \+ BETA/ })).toBeInTheDocument();

    await userEvent.type(within(dialog).getByLabelText("Find a company"), "gam");
    expect(await within(dialog).findByLabelText("GAMMA")).toBeInTheDocument();
    expect(searched).toContain("gam");

    await userEvent.click(within(dialog).getByRole("button", { name: "Remove ACME" }));
    expect(changes.at(-1)?.map((c) => c.company_id)).toEqual(["c2"]);

    await userEvent.click(within(dialog).getByRole("button", { name: "All companies" }));
    expect(changes.at(-1)).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("narrows to fiscal years and a basis, and names them in the scope", async () => {
    server.use(http.get(`${V1}/companies`, () => HttpResponse.json({ companies: COMPANIES })));
    const changes: ScopeContext[] = [];
    function WithContext() {
      const [context, setContext] = useState<ScopeContext>(EMPTY_CONTEXT);
      return (
        <ScopePicker
          value={[{ company_id: "c1", name: "ACME" }]}
          onChange={() => {}}
          context={context}
          onContextChange={(next) => {
            setContext(next);
            changes.push(next);
          }}
          fiscalYears={["FY2025-26", "FY2024-25", "FY2023-24"]}
        />
      );
    }
    renderWithQuery(<WithContext />);
    await userEvent.click(screen.getByRole("button", { name: "Scope: ACME" }));
    const dialog = screen.getByRole("dialog", { name: "Research scope" });
    const years = within(dialog).getByRole("group", { name: "Fiscal years" });
    await userEvent.click(within(years).getByRole("button", { name: "FY2025-26" }));
    await userEvent.click(within(years).getByRole("button", { name: "FY2024-25" }));
    expect(within(years).getByRole("button", { name: "FY2025-26" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(within(within(dialog).getByRole("radiogroup", { name: "Basis" })).getByRole("radio", { name: "Consolidated" }));
    expect(changes.at(-1)).toEqual({ fiscalYears: ["FY2025-26", "FY2024-25"], basis: "consolidated" });
    expect(screen.getByRole("button", { name: "Scope: ACME, FY2024-25, FY2025-26, consolidated" })).toBeInTheDocument();
    // What a question then carries, and nothing when the scope is not narrowed.
    expect(messageContext(changes.at(-1)!)).toEqual({ basis: "consolidated", fiscal_years: ["FY2024-25", "FY2025-26"] });
    expect(messageContext(EMPTY_CONTEXT)).toBeUndefined();
    // There is no Report-level scope to offer.
    expect(within(dialog).queryByText(/Reports$/)).toBeNull();
  });

  it("closes on Escape", async () => {
    server.use(http.get(`${V1}/companies`, () => HttpResponse.json({ companies: COMPANIES })));
    renderWithQuery(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: /All companies/ }));
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
