import "@testing-library/jest-dom/vitest";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import { Blob as NodeBlob, File as NodeFile } from "node:buffer";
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

// The same seam for uploads. The app builds its body with `new FormData()`
// and the tests hand it `new File(...)` -- jsdom's classes, while `fetch`,
// `Request` and msw's `request.formData()` are Node's. Node 24 does not
// recognise jsdom's FormData (it goes out as text, not multipart) nor
// jsdom's File (undici's multipart parser asserts `webidl.is.File`), so
// every upload test failed in CI while Node 21 let them through. Use
// Node's FormData, File and Blob throughout, as a browser has one of each.
// Node's FormData is reached through a native Response; the body is a plain
// string with an explicit type, since a URLSearchParams here would be
// jsdom's too. test/form-data.test.ts pins this seam.
{
  const NativeFormData = Object.getPrototypeOf(
    await new Response("realm=node", {
      headers: { "content-type": "application/x-www-form-urlencoded" },
    }).formData(),
  ).constructor as typeof FormData;
  for (const scope of [globalThis, window] as unknown as Record<string, unknown>[]) {
    scope.FormData = NativeFormData;
    scope.File = NodeFile;
    scope.Blob = NodeBlob;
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

// Radix (menus, popovers, tooltips) and cmdk (the combobox) measure and
// scroll their floating layers with browser APIs jsdom leaves out.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= ResizeObserverStub as unknown as typeof ResizeObserver;
Element.prototype.scrollIntoView ??= () => undefined;
Element.prototype.hasPointerCapture ??= () => false;
Element.prototype.setPointerCapture ??= () => undefined;
Element.prototype.releasePointerCapture ??= () => undefined;

beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  cleanup();
  pathname = "/";
  searchParams = new URLSearchParams();
  Object.values(router).forEach((spy) => spy.mockReset());
});
afterAll(() => server.close());
