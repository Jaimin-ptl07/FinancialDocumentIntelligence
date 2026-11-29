import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { server } from "@/test/setup";
import { createSseParser, subscribeEvents, type SseMessage } from "./sse";

const API = "http://localhost:8000";
const PATH = "/api/v1/agent-runs/r1/events";

const frame = (seq: number, type: string) =>
  `id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify({ run_id: "r1", seq, type, payload: {}, created_at: "" })}\n\n`;

const stream = (body: string) =>
  new HttpResponse(body, { headers: { "content-type": "text/event-stream" } });

describe("createSseParser", () => {
  it("dispatches each event once, however the chunks are split", () => {
    const got: SseMessage[] = [];
    const parser = createSseParser((m) => got.push(m));
    const text = "retry: 3000\r\n\r\n: keep-alive\n\nid: 1\nevent: run.started\ndata: {\"a\":1}\n\nid: 2\ndata: line one\ndata: line two\r\n\r\n";
    // Split mid-line and in the middle of a CRLF.
    for (const chunk of [text.slice(0, 5), text.slice(5, 41), text.slice(41, 90), text.slice(90)]) parser.push(chunk);
    expect(got).toEqual([
      { id: "1", event: "run.started", data: '{"a":1}' },
      { id: "2", event: "message", data: "line one\nline two" },
    ]);
  });

  it("reports the server's retry interval and drops an unterminated final event", () => {
    const retry = vi.fn();
    const got: SseMessage[] = [];
    const parser = createSseParser((m) => got.push(m), retry);
    parser.push("retry: 2500\n\ndata: half");
    parser.end();
    expect(retry).toHaveBeenCalledWith(2500);
    expect(got).toEqual([]);
  });
});

describe("subscribeEvents", () => {
  // No real delay, but a real macrotask: `Promise.resolve()` here let a
  // client stuck between failing streams and unfinished pages spin on
  // microtasks alone, which starves every timer -- vitest's own test timeout
  // included -- so the file hung CI for six hours instead of failing.
  const instantSleep = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

  it("streams events in order and stops when the feed is finished", async () => {
    server.use(
      http.get(`${API}${PATH}`, ({ request }) =>
        request.headers.get("accept")?.includes("text/event-stream")
          ? stream(frame(1, "run.started") + frame(2, "run.completed"))
          : HttpResponse.json({ events: [], finished: true }),
      ),
    );
    const events: number[] = [];
    const statuses: string[] = [];
    await new Promise<void>((resolve) => {
      subscribeEvents<{ seq: number }>({
        path: PATH,
        cursor: null,
        idOf: (e) => String(e.seq),
        onEvent: (e) => events.push(e.seq),
        onStatus: (s) => {
          statuses.push(s);
          if (s === "finished") resolve();
        },
        sleep: instantSleep,
      });
    });
    expect(events).toEqual([1, 2]);
    expect(statuses).toEqual(["connecting", "live", "finished"]);
  });

  it("resumes after a dropped connection from the last id it saw, with nothing twice", async () => {
    const lastEventIds: (string | null)[] = [];
    let streams = 0;
    server.use(
      http.get(`${API}${PATH}`, ({ request }) => {
        if (!request.headers.get("accept")?.includes("text/event-stream")) {
          return HttpResponse.json({ events: [], finished: streams >= 2 });
        }
        streams++;
        lastEventIds.push(request.headers.get("last-event-id"));
        // The first connection drops after two events; the server would
        // resume after the id sent -- but replays 2 here, which must be dropped.
        return streams === 1
          ? stream(frame(1, "run.started") + frame(2, "tool.started"))
          : stream(frame(2, "tool.started") + frame(3, "run.completed"));
      }),
    );
    const events: number[] = [];
    await new Promise<void>((resolve) =>
      subscribeEvents<{ seq: number }>({
        path: PATH,
        cursor: null,
        idOf: (e) => String(e.seq),
        onEvent: (e) => events.push(e.seq),
        onStatus: (s) => s === "finished" && resolve(),
        sleep: instantSleep,
      }),
    );
    expect(lastEventIds).toEqual([null, "2"]);
    expect(events).toEqual([1, 2, 3]);
  });

  it("falls back to polling the event pages when streaming keeps failing", async () => {
    const afters: (string | null)[] = [];
    server.use(
      http.get(`${API}${PATH}`, ({ request }) => {
        const url = new URL(request.url);
        if (request.headers.get("accept")?.includes("text/event-stream")) {
          // A buffering proxy: JSON where a stream was asked for.
          return HttpResponse.json({ detail: "buffered" });
        }
        afters.push(url.searchParams.get("after"));
        return url.searchParams.get("after") === null
          ? HttpResponse.json({ events: [{ seq: 1 }], finished: false })
          : HttpResponse.json({ events: [{ seq: 2 }], finished: true });
      }),
    );
    const events: number[] = [];
    const statuses: string[] = [];
    await new Promise<void>((resolve) =>
      subscribeEvents<{ seq: number }>({
        path: PATH,
        cursor: null,
        idOf: (e) => String(e.seq),
        onEvent: (e) => events.push(e.seq),
        onStatus: (s) => {
          statuses.push(s);
          if (s === "finished") resolve();
        },
        maxStreamFailures: 2,
        sleep: instantSleep,
      }),
    );
    expect(statuses).toContain("polling");
    expect(afters).toEqual([null, "1"]);
    expect(events).toEqual([1, 2]);
  });

  it("stops on a settled refusal instead of hammering", async () => {
    let calls = 0;
    server.use(
      http.get(`${API}${PATH}`, () => {
        calls++;
        return HttpResponse.json({ detail: "agent run r1 not found" }, { status: 404 });
      }),
    );
    const status = await new Promise<string>((resolve) =>
      subscribeEvents({
        path: PATH,
        cursor: null,
        idOf: () => "x",
        onEvent: () => {},
        onStatus: (s) => (s === "error" || s === "finished") && resolve(s),
        sleep: instantSleep,
      }),
    );
    expect(status).toBe("error");
    expect(calls).toBe(1);
  });

  it("sends the bearer: the stream rides the session, not a cookie", async () => {
    const { login } = await import("./auth");
    server.use(
      http.post(`${API}/auth/login`, () => HttpResponse.json({ access_token: "tok-1", expires_in: 900 })),
      http.get(`${API}${PATH}`, ({ request }) =>
        request.headers.get("authorization") === "Bearer tok-1"
          ? request.headers.get("accept")?.includes("text/event-stream")
            ? stream(frame(1, "run.completed"))
            : HttpResponse.json({ events: [], finished: true })
          : HttpResponse.json({ detail: "no bearer" }, { status: 403 }),
      ),
    );
    await login("a@b.c", "pw");
    const events: number[] = [];
    await new Promise<void>((resolve) =>
      subscribeEvents<{ seq: number }>({
        path: PATH,
        cursor: null,
        idOf: (e) => String(e.seq),
        onEvent: (e) => events.push(e.seq),
        onStatus: (s) => (s === "finished" || s === "error") && resolve(),
        sleep: instantSleep,
      }),
    );
    expect(events).toEqual([1]);
    const { clearSession } = await import("./auth");
    clearSession();
  });
});
