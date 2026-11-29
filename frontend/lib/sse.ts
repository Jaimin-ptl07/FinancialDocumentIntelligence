/** Server-sent events over `fetch`, not `EventSource` (S9, #38; closes #70).
 *
 *  The browser's native EventSource cannot send an `Authorization` header,
 *  and this app's access token lives only in memory (lib/auth, ADR-0002) --
 *  there is no session cookie on API routes for EventSource to ride. So the
 *  stream is read with `authorizedFetch` (bearer attached, one silent refresh
 *  on a 401) and parsed here, per the WHATWG event-stream format.
 *
 *  `subscribeEvents` is the whole client: it streams, and on a dropped
 *  connection reconnects with `Last-Event-ID` set to the last id it saw, so
 *  the server resumes exactly after it -- nothing lost, nothing twice. When
 *  streaming keeps failing (a proxy that buffers, a network that drops long
 *  responses) it falls back to polling the event-page endpoint, which serves
 *  the same events from the same cursor. */

import { ApiError, authorizedFetch, detailOf } from "./auth";

export interface SseMessage {
  /** `id:` of the message, or null when it carried none. */
  id: string | null;
  /** `event:` -- "message" when absent, per the spec. */
  event: string;
  data: string;
}

/** An incremental event-stream parser: feed it chunks of text as they
 *  arrive (split anywhere, even mid-line or mid-CRLF); it calls `onMessage`
 *  once per dispatched event and `onRetry` for a `retry:` field. Comments
 *  (`: keep-alive`) and blank `data` events are dropped, as the spec says. */
export function createSseParser(
  onMessage: (message: SseMessage) => void,
  onRetry?: (ms: number) => void,
): { push: (chunk: string) => void; end: () => void } {
  let buffer = "";
  let data: string[] = [];
  let event = "";
  let id: string | null = null;
  let sawId = false;
  let pendingCr = false;

  const dispatch = () => {
    if (data.length > 0) {
      onMessage({ id: sawId ? id : null, event: event || "message", data: data.join("\n") });
    }
    data = [];
    event = "";
    sawId = false;
  };

  const line = (text: string) => {
    if (text === "") return dispatch();
    if (text.startsWith(":")) return;
    const colon = text.indexOf(":");
    const field = colon === -1 ? text : text.slice(0, colon);
    let value = colon === -1 ? "" : text.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "data") data.push(value);
    else if (field === "event") event = value;
    else if (field === "id" && !value.includes("\0")) {
      id = value;
      sawId = true;
    } else if (field === "retry" && /^\d+$/.test(value)) onRetry?.(Number(value));
  };

  return {
    push(chunk: string) {
      let text = chunk;
      // A CR that ended the previous chunk may be half of a CRLF.
      if (pendingCr && text.startsWith("\n")) text = text.slice(1);
      pendingCr = false;
      buffer += text;
      let start = 0;
      for (let i = 0; i < buffer.length; i++) {
        const ch = buffer[i];
        if (ch !== "\n" && ch !== "\r") continue;
        line(buffer.slice(start, i));
        if (ch === "\r") {
          if (i + 1 === buffer.length) pendingCr = true;
          else if (buffer[i + 1] === "\n") i++;
        }
        start = i + 1;
      }
      buffer = buffer.slice(start);
    },
    end() {
      // An unterminated final event is discarded, as the spec requires.
      buffer = "";
      data = [];
    },
  };
}

/** Read one SSE response to its end. Resolves when the server closes the
 *  stream; rejects on a network error or abort. */
export async function readSse(
  response: Response,
  onMessage: (message: SseMessage) => void,
  onRetry?: (ms: number) => void,
): Promise<void> {
  if (!response.body) throw new Error("the event stream has no body");
  const parser = createSseParser(onMessage, onRetry);
  const reader = response.body.getReader();
  // `stream: true` keeps a multi-byte character split across chunks intact.
  const decoder = new TextDecoder();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      if (value) parser.push(decoder.decode(value, { stream: true }));
    }
    parser.push(decoder.decode());
  } finally {
    parser.end();
    reader.releaseLock();
  }
}

export type FeedStatus = "connecting" | "live" | "reconnecting" | "polling" | "finished" | "error";

export interface EventPage<E> {
  events: E[];
  finished: boolean;
}

export interface SubscribeOptions<E> {
  /** The API path of the stream, without query (e.g. `/api/v1/agent-runs/x/events`). */
  path: string;
  /** Where to resume from: the id of the last event already held, or null. */
  cursor: string | null;
  /** One parsed event's id (its resume cursor). */
  idOf: (event: E) => string;
  onEvent: (event: E) => void;
  onStatus?: (status: FeedStatus, detail?: string) => void;
  /** The query parameter the page endpoint reads the cursor from. */
  afterParam?: string;
  /** Consecutive stream failures before falling back to polling. */
  maxStreamFailures?: number;
  pollMs?: number;
  /** Test seam: the delay between attempts. */
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
}

const abortable = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    if (signal.aborted) return reject(signal.reason);
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(signal.reason);
      },
      { once: true },
    );
  });

/** Follow an event feed until it finishes or `unsubscribe` is called.
 *  Returns the unsubscribe function. Events are delivered in order and
 *  never twice: an event whose id was already seen is dropped. */
export function subscribeEvents<E>(options: SubscribeOptions<E>): () => void {
  const {
    path,
    idOf,
    onEvent,
    onStatus,
    afterParam = "after",
    maxStreamFailures = 3,
    pollMs = 2_000,
    sleep = abortable,
  } = options;
  const controller = new AbortController();
  const { signal } = controller;
  let cursor = options.cursor;
  const seen = new Set<string>();
  let retryMs = 3_000;

  const deliver = (event: E) => {
    const id = idOf(event);
    if (seen.has(id)) return;
    seen.add(id);
    cursor = id;
    onEvent(event);
  };

  const page = async (): Promise<EventPage<E>> => {
    const query = cursor === null ? "" : `?${afterParam}=${encodeURIComponent(cursor)}`;
    const response = await authorizedFetch(`${path}${query}`, { signal });
    if (!response.ok) {
      throw new ApiError(
        `GET ${path} failed (${response.status}): ${await detailOf(response)}`,
        response.status,
      );
    }
    return (await response.json()) as EventPage<E>;
  };

  const stream = async (): Promise<void> => {
    const headers: Record<string, string> = { Accept: "text/event-stream" };
    if (cursor !== null) headers["Last-Event-ID"] = cursor;
    const response = await authorizedFetch(path, { headers, signal });
    if (!response.ok) {
      throw new ApiError(
        `GET ${path} (stream) failed (${response.status}): ${await detailOf(response)}`,
        response.status,
      );
    }
    if (!(response.headers.get("content-type") ?? "").includes("text/event-stream")) {
      throw new Error("the server did not answer with an event stream");
    }
    onStatus?.("live");
    await readSse(
      response,
      (message) => {
        if (!message.data) return;
        try {
          deliver(JSON.parse(message.data) as E);
        } catch {
          /* a malformed event is skipped; the next one still arrives */
        }
      },
      (ms) => {
        retryMs = ms;
      },
    );
  };

  const run = async () => {
    let failures = 0;
    onStatus?.("connecting");
    // Streaming, with reconnects.
    while (!signal.aborted && failures < maxStreamFailures) {
      try {
        await stream();
        failures = 0;
        // The server closes a stream once the feed is finished -- but a
        // proxy may close it early too. One page call tells them apart.
        const settled = await page();
        settled.events.forEach(deliver);
        if (settled.finished) {
          onStatus?.("finished");
          return;
        }
      } catch (error) {
        if (signal.aborted) return;
        // 4xx is a settled answer (gone, not mine): stop, don't hammer.
        if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
          onStatus?.("error", error.message);
          return;
        }
        failures++;
      }
      if (failures >= maxStreamFailures) break;
      onStatus?.("reconnecting");
      try {
        await sleep(Math.min(retryMs * Math.max(failures, 1), 15_000), signal);
      } catch {
        return;
      }
    }
    // Polling fallback: the same events, the same cursor, a page at a time.
    onStatus?.("polling");
    while (!signal.aborted) {
      try {
        const next = await page();
        next.events.forEach(deliver);
        if (next.finished) {
          onStatus?.("finished");
          return;
        }
      } catch (error) {
        if (signal.aborted) return;
        if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
          onStatus?.("error", error.message);
          return;
        }
      }
      try {
        await sleep(pollMs, signal);
      } catch {
        return;
      }
    }
  };

  void run();
  return () => controller.abort();
}
