import type { NextConfig } from "next";

/** Old addresses of the screens #82 folded into the four sections (ADR-0017),
 *  so bookmarks and links in old Research reports keep working. Temporary
 *  (307), not permanent: the targets are being redesigned (#83-#89) and a
 *  browser must not cache a 308 to a page that may move again. Exported for
 *  next.config.test.ts. `/documents/[docId]` is NOT redirected: Evidence for
 *  a Report not yet filed under a Company still opens there. */
export const LEGACY_REDIRECTS = [
  { source: "/documents", destination: "/companies", permanent: false },
  { source: "/ingest", destination: "/companies", permanent: false },
  { source: "/schema", destination: "/schemas", permanent: false },
  { source: "/activity", destination: "/audit", permanent: false },
  { source: "/activity/:runId", destination: "/audit?run=:runId", permanent: false },
  // The Quality and Costing screens are gone; their old addresses land on
  // the nearest section rather than a 404.
  { source: "/analytics", destination: "/companies", permanent: false },
  { source: "/costing", destination: "/companies", permanent: false },
  { source: "/documents/:docId/costing", destination: "/documents/:docId", permanent: false },
];

// output:"standalone" makes `next build` emit .next/standalone -- server.js
// plus a pruned node_modules -- which docker/frontend.prod.Dockerfile runs as
// the production image. No effect on `next dev`, which the local `ui` profile
// still uses via docker/frontend.Dockerfile.
const nextConfig: NextConfig = {
  output: "standalone",
  async redirects() {
    return LEGACY_REDIRECTS;
  },
};

export default nextConfig;
