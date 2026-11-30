import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { draft, field, version } from "@/test/schemaFixtures";
import { VersionsPanel } from "./VersionsPanel";

const revenue = field("f1", "Revenue");
const capex = field("f2", "Capex");

const summaries = [
  { version: 2, definition_hash: "h2", field_count: 1, notes: "Drops capex, rewords revenue", published_by: "u1",
    published_by_email: "analyst@example.test", published_at: "2026-11-10T10:00:00Z", source_version: null },
  { version: 1, definition_hash: "h1", field_count: 2, notes: "", published_by: null,
    published_by_email: null, published_at: "2026-11-01T10:00:00Z", source_version: "4.3" },
];

function serve() {
  server.use(
    http.get(`${V1}/extraction-schemas/s1/versions`, () => HttpResponse.json({ versions: summaries })),
    http.get(`${V1}/extraction-schemas/s1/draft`, () => HttpResponse.json(draft(9, [revenue]))),
  );
}

describe("VersionsPanel", () => {
  it("lists versions with author, date and note", async () => {
    serve();
    renderWithQuery(<VersionsPanel schemaId="s1" editable />);
    const table = await screen.findByRole("table", { name: "Published versions" });
    const [, v2, v1] = within(table).getAllByRole("row");
    expect(v2).toHaveTextContent("analyst@example.test");
    expect(v2).toHaveTextContent("Drops capex, rewords revenue");
    expect(v1).toHaveTextContent("FDI");
    expect(v1).toHaveTextContent("—");
  });

  it("diffs two versions: added, removed and changed Fields", async () => {
    const asked: string[] = [];
    serve();
    server.use(http.get(`${V1}/extraction-schemas/s1/versions/2/diff`, ({ request }) => {
      asked.push(new URL(request.url).searchParams.get("against") ?? "");
      return HttpResponse.json({
        from_version: 1, to_version: 2,
        added: [field("f3", "EBITDA")], removed: [capex],
        changed: [{ field_id: "f1", name: "Revenue", changed: ["description", "unit"] }],
      });
    }));
    renderWithQuery(<VersionsPanel schemaId="s1" editable={false} />);
    const compare = await screen.findByRole("region", { name: "Compare versions" });
    expect(within(compare).getByLabelText("From")).toHaveValue("1");
    expect(within(compare).getByLabelText("To")).toHaveValue("2");
    await userEvent.click(within(compare).getByRole("button", { name: "Compare" }));
    const diff = await screen.findByRole("region", { name: "Changes from v1 to v2" });
    expect(within(diff).getByRole("list", { name: "Added" })).toHaveTextContent("EBITDA");
    expect(within(diff).getByRole("list", { name: "Removed" })).toHaveTextContent("Capex");
    expect(within(diff).getByRole("list", { name: "Changed" })).toHaveTextContent("Revenue — description, unit");
    expect(asked).toEqual(["1"]);
    // Read-only: nothing to restore into.
    expect(screen.queryByRole("button", { name: /^Restore/ })).not.toBeInTheDocument();
  });

  it("views a version read-only", async () => {
    serve();
    server.use(http.get(`${V1}/extraction-schemas/s1/versions/1`, () => HttpResponse.json(version("s1", 1, [revenue, capex]))));
    renderWithQuery(<VersionsPanel schemaId="s1" editable />);
    await userEvent.click(await screen.findByRole("button", { name: "View v1" }));
    const view = await screen.findByRole("region", { name: "Version 1, read-only" });
    await within(view).findByRole("heading", { name: "Revenue" });
    expect(within(view).getByRole("group", { name: "Definition of Revenue" })).toBeDisabled();
  });

  it("restores an old version into the draft at the draft's revision", async () => {
    let body: unknown = null;
    const onRestored = vi.fn();
    serve();
    server.use(http.post(`${V1}/extraction-schemas/s1/versions/1/restore`, async ({ request }) => {
      body = await request.json();
      return HttpResponse.json(draft(10, [revenue, capex], { added: [capex] }, 2));
    }));
    renderWithQuery(<VersionsPanel schemaId="s1" editable onRestored={onRestored} />);
    await userEvent.click(await screen.findByRole("button", { name: "Restore v1" }));
    const dialog = screen.getByRole("dialog", { name: "Restore v1 into the draft?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Restore v1" }));
    await waitFor(() => expect(onRestored).toHaveBeenCalledWith(1));
    expect(body).toEqual({ revision: 9 });
    expect(screen.getByRole("status")).toHaveTextContent("Restored v1 into the draft");
  });
});
