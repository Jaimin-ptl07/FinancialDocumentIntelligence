/** Every query parameter the API client sends must be one the API declares.
 *
 *  `check:api` keeps the generated types in step with the OpenAPI snapshot,
 *  but query strings are built from plain object keys in lib/api/v1client.ts,
 *  which no type checks. A wrong name (`concepts` for `concept`) is silently
 *  ignored or rejected with 422 by the server, while MSW mocks that read the
 *  same wrong name keep the unit tests green. This reads the client source
 *  and compares each `qs({...})` key with the snapshot. */

import { readFileSync } from "node:fs";
import path from "node:path";

import { describe, expect, it } from "vitest";

const root = path.resolve(__dirname, "..");
const spec = JSON.parse(readFileSync(path.join(root, "lib/api/v1-openapi.json"), "utf8")) as {
  paths: Record<string, Record<string, { parameters?: { name: string; in: string }[] }>>;
};
const client = readFileSync(path.join(root, "lib/api/v1client.ts"), "utf8");

const shape = (p: string) => p.replace(/\{[^}]+\}/g, "{}");

/** Query parameter names per path, across its methods. */
const declared = new Map<string, Set<string>>();
for (const [p, ops] of Object.entries(spec.paths)) {
  const key = shape(p.replace(/^\/api\/v1/, ""));
  const names = declared.get(key) ?? new Set<string>();
  for (const op of Object.values(ops)) {
    for (const param of op?.parameters ?? []) if (param.in === "query") names.add(param.name);
  }
  declared.set(key, names);
}

/** `${V1}/a/${enc(x)}/b${qs({ k1, k2: v })}` -> ["/a/{}/b", ["k1", "k2"]] */
const calls = [...client.matchAll(/`\$\{V1\}((?:[^`$]|\$\{enc\([^)]*\)\})*)\$\{qs\(\{([\s\S]*?)\}\)\}`/g)].map(
  (m) => {
    const route = shape(m[1].replace(/\$\{enc\([^)]*\)\}/g, "{x}"));
    const keys = m[2]
      .split(/,(?![^(]*\))/)
      .map((part) => part.replace(/\/\/.*$/gm, "").split(":")[0].trim())
      .filter((k) => /^[a-z_]+$/.test(k));
    return { route, keys };
  },
);

describe("API client query parameters", () => {
  it("finds the client's query-string calls", () => {
    expect(calls.length).toBeGreaterThan(5);
  });

  it.each(calls.map((c) => [c.route, c]))("%s sends only declared parameters", (_route, call) => {
    const names = declared.get(call.route);
    expect(names, `${call.route} is not in the OpenAPI snapshot`).toBeDefined();
    expect(call.keys.filter((k) => !names!.has(k))).toEqual([]);
  });
});
