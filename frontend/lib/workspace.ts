"use client";

/** The Workspace the analyst is working in: a FILTER on the Companies list,
 *  never a gate (ADR-0014). The choice lives in the address
 *  (`/companies?workspace=<id>`) so a link carries it, and is remembered
 *  here so it holds from one visit to the next. `null` is "All companies". */

import { useSyncExternalStore } from "react";

const KEY = "fdi-workspace";
const EVENT = "fdi-workspace-change";

let memory: string | null = null;

function read(): string | null {
  try {
    return localStorage.getItem(KEY) ?? memory;
  } catch {
    return memory;
  }
}

function subscribe(onChange: () => void) {
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

export function rememberWorkspace(id: string | null) {
  memory = id;
  try {
    if (id) localStorage.setItem(KEY, id);
    else localStorage.removeItem(KEY);
  } catch {
    // Private browsing: the choice holds for this tab only.
  }
  window.dispatchEvent(new Event(EVENT));
}

/** The remembered Workspace id (`null` for none, and on the server). */
export function useRememberedWorkspace(): string | null {
  return useSyncExternalStore(subscribe, read, () => null);
}

/** Where Companies opens for a Workspace choice. */
export const companiesHref = (workspaceId: string | null) =>
  workspaceId ? `/companies?workspace=${encodeURIComponent(workspaceId)}` : "/companies";
