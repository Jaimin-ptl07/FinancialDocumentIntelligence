"use client";

/** What the Research screen remembers on this device (localStorage, like the
 *  theme and lib/preferences): which Conversations are pinned, and whether
 *  the Evidence pane and the Conversation list are open.
 *
 *  Pins live here because the API has no pin on a Conversation yet: they do
 *  not follow the reader to another browser. */

import { useSyncExternalStore } from "react";

const EVENT = "fdi-research-prefs-change";

function subscribe(onChange: () => void) {
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

function readRaw(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeRaw(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Private browsing: nothing is remembered.
  }
  window.dispatchEvent(new Event(EVENT));
}

// ------------------------------------------------------------------- pins

const PINS_KEY = "fdi-research-pins";
const NO_PINS: readonly string[] = [];
let pinsRaw: string | null = null;
let pins: readonly string[] = NO_PINS;

function parsePins(raw: string | null): readonly string[] {
  if (!raw) return NO_PINS;
  try {
    const value: unknown = JSON.parse(raw);
    return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : NO_PINS;
  } catch {
    return NO_PINS;
  }
}

/** A stable array between changes, as useSyncExternalStore requires. */
function readPins(): readonly string[] {
  const raw = readRaw(PINS_KEY);
  if (raw !== pinsRaw) {
    pinsRaw = raw;
    pins = parsePins(raw);
  }
  return pins;
}

export function setPinned(conversationId: string, pinned: boolean) {
  const rest = readPins().filter((id) => id !== conversationId);
  writeRaw(PINS_KEY, JSON.stringify(pinned ? [conversationId, ...rest] : rest));
}

/** The pinned Conversation ids, most recently pinned first. */
export function usePinnedConversations(): readonly string[] {
  return useSyncExternalStore(subscribe, readPins, () => NO_PINS);
}

// ------------------------------------------------------------------ panes

function useFlag(key: string, fallback: boolean): [boolean, (next: boolean) => void] {
  const raw = useSyncExternalStore(
    subscribe,
    () => readRaw(key),
    () => null,
  );
  const value = raw === "open" ? true : raw === "closed" ? false : fallback;
  return [value, (next) => writeRaw(key, next ? "open" : "closed")];
}

/** Whether the Evidence pane is open (it is, until the reader closes it). */
export const useEvidencePaneOpen = () => useFlag("fdi-research-evidence", true);

/** Whether the Conversation list is shown beside the thread on a wide screen. */
export const useConversationListOpen = () => useFlag("fdi-research-list", true);

// ---------------------------------------------------------- question scope

/** The Fiscal years and basis chosen for a Conversation's questions. The API
 *  keeps only a Conversation's Companies, so these are held for the browser
 *  session and travel with each question. */
export interface RememberedContext {
  basis: "consolidated" | "standalone" | null;
  fiscalYears: string[];
}

const contextKey = (conversationId: string) => `fdi-research-context:${conversationId}`;

export function rememberContext(conversationId: string, context: RememberedContext) {
  try {
    sessionStorage.setItem(contextKey(conversationId), JSON.stringify(context));
  } catch {
    // Not remembered: the scope chip shows what is in force either way.
  }
}

export function recallContext(conversationId: string): RememberedContext {
  try {
    const v = JSON.parse(sessionStorage.getItem(contextKey(conversationId)) ?? "null") as Partial<RememberedContext> | null;
    return {
      basis: v?.basis === "consolidated" || v?.basis === "standalone" ? v.basis : null,
      fiscalYears: Array.isArray(v?.fiscalYears) ? v.fiscalYears.filter((y): y is string => typeof y === "string") : [],
    };
  } catch {
    return { basis: null, fiscalYears: [] };
  }
}
