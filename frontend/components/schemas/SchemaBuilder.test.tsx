import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { SchemaEditor } from "./SchemaBuilder";

const field = (id: string, name: string) => ({
  field_id: id, name, description: "", data_type: "decimal", unit: "INR crore", instructions: "", statement: null,
  group: "pl", tag: null, aliases: [], note_aliases: [], periods: [], allowed_values: [], origin: "extracted",
  derivation: null, required: false, validation: {}, extra: {}, definition_hash: null,
});

const draft = (revision: number, fields: ReturnType<typeof field>[], added: ReturnType<typeof field>[] = []) => ({
  schema_id: "s1", revision, base_version: 1, review_threshold: 0.6, unpublished: added.length > 0,
  groups: [{ key: "pl", title: "Profit and loss", retrieval_query: "p&l", locator_keywords: [], basis_preference: "consolidated", statement: null }],
  fields, changes: { added, removed: [], changed: [] },
});

describe("SchemaEditor", () => {
  it("adds a Field to the draft, shows what changed, and publishes with the draft's revision", async () => {
    const writes: [string, unknown][] = [];
    const revenue = field("f1", "Revenue");
    const margin = field("f2", "Operating margin");
    server.use(
      http.get(`${V1}/extraction-schemas/s1`, () => HttpResponse.json({ id: "s1", name: "My schema", description: "", is_standard: false,
        owned_by_me: true, owner_user_id: "u1", latest_version: 1, field_count: 1, created_at: "", updated_at: "" })),
      http.get(`${V1}/extraction-schemas/s1/draft`, () => HttpResponse.json(draft(4, [revenue]))),
      http.get(`${V1}/extraction-schemas/s1/versions`, () => HttpResponse.json({ versions: [] })),
      http.post(`${V1}/extraction-schemas/s1/draft/fields`, async ({ request }) => {
        writes.push(["add", await request.json()]);
        return HttpResponse.json(draft(5, [revenue, margin], [margin]), { status: 201 });
      }),
      http.post(`${V1}/extraction-schemas/s1/draft/publish`, async ({ request }) => {
        writes.push(["publish", await request.json()]);
        return HttpResponse.json({}, { status: 201 });
      }),
    );
    renderWithQuery(<SchemaEditor schemaId="s1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Add a Field" }));
    const form = screen.getByRole("form", { name: "New Field" });
    await userEvent.type(within(form).getByLabelText("Name"), "Operating margin");
    await userEvent.click(within(form).getByRole("button", { name: "Save to draft" }));

    const changes = await screen.findByRole("region", { name: "Changes since the published version" });
    expect(changes).toHaveTextContent("Unpublished changes: 1");
    expect(changes).toHaveTextContent("Operating margin added");
    await userEvent.type(screen.getByLabelText("Release notes"), "Adds operating margin");
    await userEvent.click(screen.getByRole("button", { name: "Publish" }));
    await waitFor(() => expect(writes.map(([k]) => k)).toEqual(["add", "publish"]));
    expect(writes[0][1]).toMatchObject({ revision: 4, field: { name: "Operating margin", data_type: "decimal", group: "pl" } });
    expect(writes[1][1]).toEqual({ revision: 5, notes: "Adds operating margin" });
  });
});
