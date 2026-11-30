import { describe, expect, it } from "vitest";

import { field, groups } from "@/test/schemaFixtures";
import { buildTree, draftLabel, filterTree, moveField, nudgeField, sameFields, toFieldInput } from "./schemaDraft";

const a = field("a", "Revenue", { tag: "REV" });
const b = field("b", "Capex", { group: null, statement: "cash_flow", aliases: ["purchase of PPE"] });
const c = field("c", "Other income", { group: null });

describe("the schema tree", () => {
  it("puts each Field under its group, else its statement, else Other Fields", () => {
    const tree = buildTree([a, b, c], groups);
    expect(tree.map((s) => [s.title, s.basis, s.fields.map((f) => f.field_id)])).toEqual([
      ["Profit and loss", "consolidated", ["a"]],
      ["Cash Flow", null, ["b"]],
      ["Other Fields", null, ["c"]],
    ]);
  });

  it("finds a Field by label, tag or alias and drops empty sections", () => {
    const tree = buildTree([a, b, c], groups);
    expect(filterTree(tree, "rev").flatMap((s) => s.fields.map((f) => f.field_id))).toEqual(["a"]);
    expect(filterTree(tree, "ppe").map((s) => s.title)).toEqual(["Cash Flow"]);
  });

  it("moves a Field before another, or one step with the keyboard", () => {
    expect(moveField([a, b, c], "c", "a").map((f) => f.field_id)).toEqual(["c", "a", "b"]);
    expect(moveField([a, b, c], "a", "missing")).toEqual([a, b, c]);
    expect(nudgeField([a, b, c], "b", -1).map((f) => f.field_id)).toEqual(["b", "a", "c"]);
    expect(nudgeField([a, b, c], "a", -1)).toEqual([a, b, c]);
  });
});

describe("the draft", () => {
  it("says how it stands against the latest version", () => {
    expect(draftLabel(3, 5, true)).toBe("Draft — 3 changes since v5");
    expect(draftLabel(1, 5, true)).toBe("Draft — 1 change since v5");
    expect(draftLabel(0, 5, false)).toBe("No changes since v5");
    expect(draftLabel(0, 5, true)).toBe("Draft — unpublished changes since v5");
    expect(draftLabel(2, null, true)).toBe("Draft — not yet published");
  });

  it("sends a Field back exactly as read, without its read-only hash", () => {
    const input = toFieldInput({ ...a, definition_hash: "h" });
    expect(input).not.toHaveProperty("definition_hash");
    expect(input).toMatchObject({ field_id: "a", name: "Revenue", tag: "REV", derivation: null });
    expect(sameFields([a, b], [a, b])).toBe(true);
    expect(sameFields([a, b], [b, a])).toBe(false);
  });
});
