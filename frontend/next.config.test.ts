/** The legacy addresses #82 retired still lead somewhere (ADR-0017). */

import { describe, expect, it } from "vitest";

import nextConfig, { LEGACY_REDIRECTS } from "./next.config";

/** Resolve a path against the redirect table the way Next does for these
 *  simple patterns: exact segments, `:param` captures one segment. */
function resolve(path: string): string | null {
  for (const r of LEGACY_REDIRECTS) {
    const names: string[] = [];
    const pattern = new RegExp(
      `^${r.source.replace(/:(\w+)/g, (_, name: string) => {
        names.push(name);
        return "([^/]+)";
      })}$`,
    );
    const m = path.match(pattern);
    if (!m) continue;
    return names.reduce((dest, name, i) => dest.replace(`:${name}`, m[i + 1]), r.destination);
  }
  return null;
}

describe("legacy redirects", () => {
  it.each([
    ["/documents", "/companies"],
    ["/ingest", "/companies"],
    ["/schema", "/schemas"],
    ["/activity", "/audit"],
    ["/activity/run-42", "/audit?run=run-42"],
    ["/analytics", "/companies"],
    ["/costing", "/companies"],
    ["/documents/doc-1/costing", "/documents/doc-1"],
  ])("%s -> %s", (from, to) => {
    expect(resolve(from)).toBe(to);
  });

  it("leaves a Report's own page and the new sections alone", () => {
    for (const path of ["/documents/doc-1", "/schemas", "/schemas/abc", "/audit", "/companies"]) {
      expect(resolve(path)).toBeNull();
    }
  });

  it("is what next.config serves, and none of it is permanent", async () => {
    expect(await nextConfig.redirects!()).toBe(LEGACY_REDIRECTS);
    expect(LEGACY_REDIRECTS.every((r) => r.permanent === false)).toBe(true);
  });
});
