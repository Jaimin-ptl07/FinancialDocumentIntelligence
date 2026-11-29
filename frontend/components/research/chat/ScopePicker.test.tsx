import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { type ScopeCompany, ScopePicker, scopeLabel } from "./ScopePicker";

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
    const dialog = screen.getByRole("dialog", { name: "Choose the companies to research" });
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

  it("closes on Escape", async () => {
    server.use(http.get(`${V1}/companies`, () => HttpResponse.json({ companies: COMPANIES })));
    renderWithQuery(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: /All companies/ }));
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
