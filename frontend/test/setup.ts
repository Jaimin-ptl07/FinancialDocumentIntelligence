import "@testing-library/jest-dom/vitest";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import { File as NodeFile } from "node:buffer";
import { transferableAbortController } from "node:util";
import { handlers } from "./handlers";

// jsdom installs its own AbortController/AbortSignal, but `fetch` and
// `Request` here are Node's -- and Node 24's fetch refuses a foreign signal
// ("RequestInit: Expected signal ... to be an instance of AbortSignal"), so
// every fetch carrying one (lib/sse.ts's stream) failed in CI while Node 21
// let it through. A browser has one realm; give the tests one too, using
// Node's own classes (util hands out a native controller, hence its class).
// test/abort-signal.test.ts pins this seam.
{
  const native = transferableAbortController();
  const NativeAbortController = native.constructor as typeof AbortController;
  const NativeAbortSignal = native.signal.constructor as typeof AbortSignal;
  for (const scope of [globalThis, window] as unknown as Record<string, unknown>[]) {
    scope.AbortController = NativeAbortController;
    scope.AbortSignal = NativeAbortSignal;
  }
}

export const server = setupServer(...handlers);

/** `usePathname` returns null outside a real App Router tree, which would make
 *  every component that reads it throw under test. Tests set the path they are
 *  pretending to be on via `setPathname`. */
let pathname = "/";
export function setPathname(next: string) {
  pathname = next;
}

/** Likewise the query string, for pages that read `useSearchParams`. */
let searchParams = new URLSearchParams();
export function setSearchParams(next: string) {
  searchParams = new URLSearchParams(next);
}

/** One router for the whole test, so a test can assert where a component
 *  navigated (`expect(router.replace).toHaveBeenCalledWith(...)`). Its spies
 *  are reset after each test. */
export const router = {
  push: vi.fn(),
  replace: vi.fn(),
  back: vi.fn(),
  refresh: vi.fn(),
  prefetch: vi.fn(),
};

vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useRouter: () => router,
  useSearchParams: () => searchParams,
  useParams: () => ({}),
}));

// jsdom has no matchMedia implementation at all. Components read it to sense
// prefers-color-scheme (see Spine's theme toggle); without this, any such
// read throws "window.matchMedia is not a function" the moment a test
// mounts them, regardless of what the test is actually checking.
if (typeof window.matchMedia !== "function") {
  window.matchMedia = (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(() => false),
  });
}

/** The same two-realm seam as the AbortSignal above, for uploads: the app
 *  builds its body with jsdom's FormData and the tests hand it jsdom Files
 *  (a jsdom <input type=file> only holds those), but Node 24's fetch does not
 *  recognise a foreign FormData and sends it as text -- so every upload
 *  arrived without "multipart/form-data" in CI while Node 21 let it through.
 *  Unlike the signal, these cannot simply be swapped for Node's classes, so
 *  fetch converts a jsdom FormData to Node's on the way in. Installed after
 *  `server.listen`, so it wraps msw's interception rather than being
 *  bypassed by it. test/form-data.test.ts pins this seam. */
let restoreFetch: (() => void) | null = null;

async function bytesOf(blob: Blob): Promise<ArrayBuffer> {
  if (typeof blob.arrayBuffer === "function") return blob.arrayBuffer();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(blob);
  });
}

async function bridgeFormDataToNode(): Promise<void> {
  // Node's own FormData class, reached through a native Response (jsdom
  // has replaced the global one). The body is a plain string with an
  // explicit type: a URLSearchParams here would be jsdom's too, which
  // Node 24 sends as text -- and then `formData()` throws.
  const nativeProto = Object.getPrototypeOf(
    await new Response("realm=node", {
      headers: { "content-type": "application/x-www-form-urlencoded" },
    }).formData(),
  ) as { constructor: new () => FormData };
  const NativeFormData = nativeProto.constructor;
  const intercepted = globalThis.fetch;
  const bridged: typeof fetch = async (input, init) => {
    const body: unknown = init?.body;
    if (!(body instanceof FormData) || Object.getPrototypeOf(body) === nativeProto) {
      return intercepted(input, init);
    }
    const native = new NativeFormData();
    for (const [name, value] of body.entries()) {
      if (typeof value === "string") {
        native.append(name, value);
      } else {
        const file = value as File;
        const bytes = await bytesOf(file);
        const copy = new NodeFile([new Uint8Array(bytes)], file.name, { type: file.type, lastModified: file.lastModified });
        native.append(name, copy as unknown as Blob, file.name);
      }
    }
    return intercepted(input, { ...init, body: native });
  };
  globalThis.fetch = bridged;
  restoreFetch = () => {
    if (globalThis.fetch === bridged) globalThis.fetch = intercepted;
  };
}

beforeAll(async () => {
  server.listen({ onUnhandledRequest: "error" });
  await bridgeFormDataToNode();
});
afterEach(() => {
  server.resetHandlers();
  cleanup();
  pathname = "/";
  searchParams = new URLSearchParams();
  Object.values(router).forEach((spy) => spy.mockReset());
});
afterAll(() => {
  restoreFetch?.();
  server.close();
});
