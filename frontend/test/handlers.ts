import { http, HttpResponse } from "msw";

const API = "http://localhost:8000";

export const handlers = [
  // No refresh cookie by default: a test that wants a session logs in (or
  // overrides this) itself. Anything that probes for one -- the PDF loader,
  // a 401 retry -- gets the anonymous answer instead of an unhandled request.
  http.post(`${API}/auth/refresh`, () =>
    HttpResponse.json({ detail: "No refresh token was presented." }, { status: 401 }),
  ),

  http.get(`${API}/documents`, () =>
    HttpResponse.json({
      documents: [
        {
          id: "doc-1",
          checksum: "abc123",
          filename: "annual-report-2025.pdf",
          byte_size: 4_200_000,
          doc_key: "annual-report-2025.pdf",
          version: 1,
          content_type: "application/pdf",
          stage_counts: { done: 15 },
        },
      ],
      total: 1,
      limit: 50,
      offset: 0,
    }),
  ),

  http.get(`${API}/documents/:docId`, ({ params }) =>
    HttpResponse.json({
      id: params.docId,
      checksum: "abc123",
      filename: "annual-report-2025.pdf",
      byte_size: 4_200_000,
      doc_key: "annual-report-2025.pdf",
      version: 1,
      content_type: "application/pdf",
    }),
  ),

  http.get(`${API}/documents/:docId/stages`, () =>
    HttpResponse.json({
      stages: [
        { name: "ocr", status: "done", error: null },
        { name: "ast", status: "running", error: null },
      ],
    }),
  ),


  // The navigation's Workspace filter asks on every gated screen; none by
  // default, so it stays out of the way of tests about something else.
  http.get(`${API}/api/v1/workspaces`, () => HttpResponse.json({ workspaces: [] })),

  // The navigation asks whether the user is an admin (the registry's
  // context answers admins only); not by default, so the rail shows the four.
  http.get(`${API}/api/v1/admin/llm-registry/context`, () =>
    HttpResponse.json({ detail: "Admins only." }, { status: 403 }),
  ),
];
