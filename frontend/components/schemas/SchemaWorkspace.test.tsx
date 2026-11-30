import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server, setSearchParams } from "@/test/setup";
import { draft, field, standard, summary, version } from "@/test/schemaFixtures";
import { SchemaWorkspace } from "./SchemaWorkspace";

const revenue = field("f1", "Revenue", { tag: "REV" });
const margin = field("f2", "Operating margin");

function ownSchema(d = draft(4, [revenue]), extra = {}) {
  server.use(
    http.get(`${V1}/extraction-schemas/s1`, () => HttpResponse.json(summary(extra))),
    http.get(`${V1}/extraction-schemas/s1/draft`, () => HttpResponse.json(d)),
    http.get(`${V1}/extraction-schemas/s1/versions`, () => HttpResponse.json({ versions: [] })),
  );
}

describe("SchemaWorkspace", () => {
  it("shows the system schema read-only, with Fork as its primary action", async () => {
    let wrote = false;
    server.use(
      http.get(`${V1}/extraction-schemas/std`, () => HttpResponse.json(standard())),
      http.get(`${V1}/extraction-schemas/std/versions/latest`, () =>
        HttpResponse.json(version("std", 4, [field("t1", "Profit after tax", { tag: "PATR" }), field("t2", "Total expenses", { tag: "TOTEXPR" })]))),
      http.get(`${V1}/extraction-schemas/std/versions`, () => HttpResponse.json({ versions: [] })),
      http.all(`${V1}/extraction-schemas/std/draft*`, () => { wrote = true; return HttpResponse.json({}); }),
    );
    renderWithQuery(<SchemaWorkspace schemaId="std" />);
    expect(await screen.findByRole("note")).toHaveTextContent("FDI's standard schema is read-only. Fork it");
    expect(screen.getByRole("button", { name: "Fork" })).toHaveClass("btn-primary");
    await screen.findByRole("heading", { name: "Profit after tax" });
    expect(screen.getByRole("group", { name: "Definition of Profit after tax" })).toBeDisabled();
    for (const name of ["Save draft", "Validate", "Discard draft", "Add a Field", "Remove Field"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.queryByRole("button", { name: /^Publish/ })).not.toBeInTheDocument();
    // The tree shows both Fields; selecting one shows it, still read-only.
    await userEvent.click(screen.getByRole("button", { name: /Total expenses/ }));
    expect(screen.getByRole("group", { name: "Definition of Total expenses" })).toBeDisabled();
    expect(wrote).toBe(false);
  });

  it("keeps edits local until Save draft, then replaces the draft at its revision", async () => {
    const puts: unknown[] = [];
    ownSchema();
    server.use(http.put(`${V1}/extraction-schemas/s1/draft`, async ({ request }) => {
      puts.push(await request.json());
      return HttpResponse.json(draft(5, [{ ...revenue, unit: "INR lakh" }], { changed: [{ field_id: "f1", name: "Revenue", changed: ["unit"] }] }));
    }));
    renderWithQuery(<SchemaWorkspace schemaId="s1" />);
    const bar = await screen.findByRole("region", { name: "Draft" });
    expect(bar).toHaveTextContent("No changes since v1");
    expect(within(bar).getByRole("button", { name: "Save draft" })).toBeDisabled();
    const unit = await screen.findByLabelText("Unit");
    await userEvent.clear(unit);
    await userEvent.type(unit, "INR lakh");
    expect(bar).toHaveTextContent("unsaved edits");
    expect(within(bar).getByRole("button", { name: "Publish as v2" })).toBeDisabled();
    await userEvent.click(within(bar).getByRole("button", { name: "Save draft" }));
    await waitFor(() => expect(screen.getByRole("region", { name: "Draft" })).toHaveTextContent("Draft — 1 change since v1"));
    expect(puts).toHaveLength(1);
    expect(puts[0]).toMatchObject({ revision: 4, fields: [{ field_id: "f1", unit: "INR lakh", tag: "REV" }], groups: [{ key: "pl" }] });
  });

  it("validates the Fields on screen and shows the results inline, by Field", async () => {
    let body: { fields?: { field_id: string }[] } = {};
    ownSchema(draft(4, [revenue, margin]));
    server.use(http.post(`${V1}/extraction-schemas/s1/draft/validate`, async ({ request }) => {
      body = (await request.json()) as typeof body;
      return HttpResponse.json({
        valid: false, field_count: 2, group_count: 1,
        errors: [{ message: "tag 'REV' appears twice", field_id: "f2", group: null }],
        warnings: [{ message: "group 'idle' has no Fields; it would be retrieved for nothing", field_id: null, group: "idle" }],
      });
    }));
    renderWithQuery(<SchemaWorkspace schemaId="s1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Validate" }));
    const results = await screen.findByRole("region", { name: "Validation results" });
    expect(results).toHaveTextContent("1 error — saving or publishing is refused until fixed");
    expect(results).toHaveTextContent("Operating margin: tag 'REV' appears twice");
    expect(results).toHaveTextContent("1 warning");
    expect(results).toHaveTextContent("group 'idle' has no Fields");
    expect(body.fields?.map((f) => f.field_id)).toEqual(["f1", "f2"]);
    // The Field with the error is flagged in the tree and explains itself.
    await userEvent.click(screen.getByRole("button", { name: /Operating margin.*has an error/ }));
    expect(screen.getByRole("list", { name: "Problems with this Field" })).toHaveTextContent("tag 'REV' appears twice");
  });

  it("publishes only with a change note, from a dialog", async () => {
    const published: unknown[] = [];
    ownSchema(draft(6, [revenue, margin], { added: [margin] }));
    server.use(http.post(`${V1}/extraction-schemas/s1/draft/publish`, async ({ request }) => {
      published.push(await request.json());
      return HttpResponse.json(version("s1", 2, [revenue, margin]), { status: 201 });
    }));
    renderWithQuery(<SchemaWorkspace schemaId="s1" />);
    const bar = await screen.findByRole("region", { name: "Draft" });
    expect(bar).toHaveTextContent("Draft — 1 change since v1");
    await userEvent.click(within(bar).getByRole("button", { name: "Publish as v2" }));
    const dialog = screen.getByRole("dialog", { name: "Publish as v2" });
    const confirm = within(dialog).getByRole("button", { name: "Publish v2" });
    expect(confirm).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText("Change note"), "   ");
    expect(confirm).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText("Change note"), "Adds operating margin");
    await userEvent.click(confirm);
    await waitFor(() => expect(published).toEqual([{ revision: 6, notes: "Adds operating margin" }]));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("discards the draft after asking", async () => {
    let discarded: unknown = null;
    ownSchema(draft(6, [revenue, margin], { added: [margin] }));
    server.use(http.post(`${V1}/extraction-schemas/s1/draft/discard`, async ({ request }) => {
      discarded = await request.json();
      return HttpResponse.json(draft(7, [revenue]));
    }));
    renderWithQuery(<SchemaWorkspace schemaId="s1" />);
    const bar = await screen.findByRole("region", { name: "Draft" });
    await userEvent.click(within(bar).getByRole("button", { name: "Discard draft" }));
    await userEvent.click(within(screen.getByRole("dialog", { name: "Discard the draft?" })).getByRole("button", { name: "Discard draft" }));
    await waitFor(() => expect(screen.getByRole("region", { name: "Draft" })).toHaveTextContent("No changes since v1"));
    expect(discarded).toEqual({ revision: 6 });
  });

  it("opens the Versions tab from the address and keeps the editor's edits while it is shown", async () => {
    setSearchParams("tab=versions");
    ownSchema();
    renderWithQuery(<SchemaWorkspace schemaId="s1" />);
    const tabs = await screen.findByRole("tablist", { name: "Schema" });
    expect(within(tabs).getByRole("tab", { name: "Versions" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("No versions yet")).toBeVisible();
    // The editor stays mounted (hidden), so nothing typed there is lost.
    const panels = screen.getAllByRole("tabpanel", { hidden: true });
    expect(panels.map((p) => [p.getAttribute("aria-label"), p.hidden])).toEqual([
      ["Editor", true], ["Versions", false], ["Extraction", true],
    ]);
    expect(within(panels[0]).getByRole("region", { name: "Draft", hidden: true })).toBeInTheDocument();
    // The Extraction tab (#87) mounts on its first visit: it polls live runs.
    expect(panels[2]).toBeEmptyDOMElement();
  });
});
