import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server } from "@/test/setup";
import { standard, summary } from "@/test/schemaFixtures";
import { formatDateTime } from "@/lib/format";
import { SchemaList } from "./SchemaList";

describe("SchemaList", () => {
  it("lists every schema with its owner, version, draft status and lineage, the standard one marked as a system schema", async () => {
    server.use(http.get(`${V1}/extraction-schemas`, () => HttpResponse.json({
      schemas: [
        standard(),
        summary({
          forked_from: { schema_id: "std", name: "FDI standard", version: 4 },
          draft: { revision: 7, base_version: 1, field_count: 3, unpublished: true, change_count: 3, added: 2, removed: 0, changed: 1 },
          last_run_at: "2026-11-20T09:00:00Z",
        }),
      ],
    })));
    renderWithQuery(<SchemaList />);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Schemas & Extraction");
    await screen.findByRole("link", { name: "FDI standard" });
    const table = screen.getByRole("table", { name: "Extraction schemas" });
    const rows = within(table).getAllByRole("row");
    const std = within(table).getByRole("link", { name: "FDI standard" }).closest("tr")!;
    expect(within(std).getByText("System")).toBeInTheDocument();
    expect(within(std).getByText("FDI")).toBeInTheDocument();
    expect(within(std).getByText("v4")).toBeInTheDocument();
    const mine = rows.find((r) => r.textContent?.includes("My schema"))!;
    expect(mine).toHaveTextContent("Forked from FDI standard v4");
    expect(mine).toHaveTextContent("Me");
    expect(mine).toHaveTextContent("Draft — 3 changes since v1");
    // Times read as relative, with the exact moment kept on the element.
    expect(mine.querySelector('time[datetime="2026-11-20T09:00:00Z"]')).toHaveAttribute("title", formatDateTime("2026-11-20T09:00:00Z"));
    expect(mine.querySelector('time[datetime="2026-11-01T00:00:00Z"]')).not.toBeNull();
    expect(within(mine).getByText("Draft — 3 changes since v1")).toHaveAttribute("data-tone", "warning");
    expect(within(std).getByText("Published")).toBeInTheDocument();
  });

  it("searches the list by name or owner, and offers to clear a search that finds nothing", async () => {
    server.use(http.get(`${V1}/extraction-schemas`, () => HttpResponse.json({ schemas: [standard(), summary()] })));
    renderWithQuery(<SchemaList />);
    await screen.findByRole("link", { name: "FDI standard" });
    const search = screen.getByRole("searchbox", { name: "Search schemas" });
    expect(search).toHaveAttribute("data-page-search");
    await userEvent.type(search, "my sch");
    expect(screen.getByRole("link", { name: "My schema" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "FDI standard" })).toBeNull();
    await userEvent.clear(search);
    await userEvent.type(search, "zzz");
    expect(screen.getByText("No schema matches that search")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show all schemas" }));
    expect(screen.getByRole("link", { name: "FDI standard" })).toBeInTheDocument();
  });

  it("opens a schema from its row, shows an empty state with one action, and retries a failed load", async () => {
    let calls = 0;
    server.use(http.get(`${V1}/extraction-schemas`, () => {
      calls += 1;
      if (calls === 1) return HttpResponse.json({ detail: "The server took too long." }, { status: 503 });
      return HttpResponse.json({ schemas: calls === 2 ? [] : [summary()] });
    }));
    const { client } = renderWithQuery(<SchemaList />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Schemas did not load");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("No schemas yet")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "New schema" })).toHaveLength(2);
    await client.invalidateQueries({ queryKey: ["extraction-schemas"] });
    const link = await screen.findByRole("link", { name: "My schema" });
    link.closest("tr")!.focus();
    await userEvent.keyboard("{Enter}");
    expect(router.push).toHaveBeenCalledWith("/schemas/s1");
  });

  it("forks the standard schema's chosen version and opens the fork", async () => {
    let body: unknown = null;
    server.use(
      http.get(`${V1}/extraction-schemas`, () => HttpResponse.json({ schemas: [standard()] })),
      http.post(`${V1}/extraction-schemas/std/fork`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json(summary({ id: "fork1", forked_from: { schema_id: "std", name: "FDI standard", version: 3 } }), { status: 201 });
      }),
    );
    renderWithQuery(<SchemaList />);
    await userEvent.click(await screen.findByRole("button", { name: "Fork FDI standard" }));
    const dialog = screen.getByRole("dialog", { name: "Fork FDI standard" });
    const name = within(dialog).getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "My statements");
    await userEvent.selectOptions(within(dialog).getByLabelText("Version"), "3");
    await userEvent.click(within(dialog).getByRole("button", { name: "Fork" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/schemas/fork1"));
    expect(body).toEqual({ name: "My statements", version: 3 });
  });

  it("creates a new, empty schema", async () => {
    let body: unknown = null;
    server.use(
      http.get(`${V1}/extraction-schemas`, () => HttpResponse.json({ schemas: [] })),
      http.post(`${V1}/extraction-schemas`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json(summary({ id: "new1" }), { status: 201 });
      }),
    );
    renderWithQuery(<SchemaList />);
    await userEvent.click(screen.getByRole("button", { name: "New schema" }));
    await userEvent.type(within(screen.getByRole("dialog")).getByLabelText("Name"), "Ratios");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Create" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/schemas/new1"));
    expect(body).toEqual({ name: "Ratios", description: "" });
  });
});
