import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { server } from "@/test/setup";

/** Uploads cross the same two-realm seam as AbortSignal (see test/setup.ts):
 *  jsdom's FormData and File, Node's fetch. Under Node 24 a jsdom FormData
 *  reached the server as text, so the upload tests failed in CI only. This
 *  posts one the way the app does and checks the server sees a real
 *  multipart body with the file intact. */
describe("test environment", () => {
  it("sends a jsdom FormData as multipart/form-data, file and fields intact", async () => {
    server.use(
      http.post("http://localhost:8000/probe-upload", async ({ request }) => {
        const contentType = request.headers.get("content-type") ?? "";
        const form = await request.formData();
        const file = form.get("file") as File;
        return HttpResponse.json({
          multipart: contentType.startsWith("multipart/form-data"),
          year: form.get("fiscal_year"),
          name: file.name,
          type: file.type,
          text: await file.text(),
        });
      }),
    );
    const form = new FormData();
    form.append("file", new File(["%PDF-1.7"], "acme-2026.pdf", { type: "application/pdf" }));
    form.append("fiscal_year", "FY2025-26");

    const response = await fetch("http://localhost:8000/probe-upload", { method: "POST", body: form });

    expect(await response.json()).toEqual({
      multipart: true,
      year: "FY2025-26",
      name: "acme-2026.pdf",
      type: "application/pdf",
      text: "%PDF-1.7",
    });
  });
});
