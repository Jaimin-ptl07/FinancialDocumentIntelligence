import { configDefaults, defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import path from "node:path";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    setupFiles: ["./test/setup.ts"],
    globals: true,
    // e2e/ is Playwright's, run against a live stack (`pnpm run e2e`).
    // .next/ holds a build's own copy of node_modules (and their tests).
    exclude: [...configDefaults.exclude, "e2e/**", ".next/**"],
  },
  resolve: {
    alias: { "@": path.resolve(__dirname, ".") },
  },
});
