// Fails when lib/api/v1.d.ts is not what `pnpm run gen:api` would write from
// the committed lib/api/v1-openapi.json (S9, #38). The backend's
// tests/unit/test_v1_openapi_snapshot.py guards the other half: that the JSON
// matches the backend. Together, a backend shape change cannot land without
// the frontend types moving with it.
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const dir = mkdtempSync(path.join(tmpdir(), "fdi-api-types-"));
const fresh = path.join(dir, "v1.d.ts");
try {
  const cli = path.join(root, "node_modules", "openapi-typescript", "bin", "cli.js");
  execFileSync(process.execPath, [cli, "lib/api/v1-openapi.json", "-o", fresh], {
    cwd: root,
    stdio: "ignore",
  });
  const normalise = (text) => text.replace(/\r\n/g, "\n");
  const committed = normalise(readFileSync(path.join(root, "lib/api/v1.d.ts"), "utf8"));
  if (committed !== normalise(readFileSync(fresh, "utf8"))) {
    console.error(
      "lib/api/v1.d.ts is stale: run `pnpm run gen:api` and commit the result.",
    );
    process.exit(1);
  }
  console.log("lib/api/v1.d.ts matches lib/api/v1-openapi.json");
} finally {
  rmSync(dir, { recursive: true, force: true });
}
