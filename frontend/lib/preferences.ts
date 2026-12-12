"use client";

/** How the reader wants figures shown: a display preference, kept in
 *  localStorage like the theme. It changes how a number is PRINTED, never
 *  the number: every figure still carries its unit label. */

import { useSyncExternalStore } from "react";

import type { MoneyScale, NegativeStyle } from "./format";

export interface NumberPreferences {
  /** Indian statutory filings report in crore; million is for readers who
   *  compare with companies that do not. */
  scale: MoneyScale;
  /** Accountants' parentheses, or a minus sign drawn in the negative colour. */
  negatives: NegativeStyle;
}

export const DEFAULT_NUMBER_PREFERENCES: NumberPreferences = { scale: "crore", negatives: "parentheses" };

const KEY = "fdi-numbers";
const EVENT = "fdi-numbers-change";

let memory: NumberPreferences | null = null;
let cachedRaw: string | null = null;
let cached: NumberPreferences = DEFAULT_NUMBER_PREFERENCES;

function parse(raw: string | null): NumberPreferences {
  if (!raw) return DEFAULT_NUMBER_PREFERENCES;
  try {
    const v = JSON.parse(raw) as Partial<NumberPreferences>;
    return {
      scale: v.scale === "lakh" || v.scale === "million" ? v.scale : "crore",
      negatives: v.negatives === "minus" ? "minus" : "parentheses",
    };
  } catch {
    return DEFAULT_NUMBER_PREFERENCES;
  }
}

/** A stable object between changes, as useSyncExternalStore requires. */
function read(): NumberPreferences {
  if (memory) return memory;
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(KEY);
  } catch {
    // fall through to the default
  }
  if (raw !== cachedRaw) {
    cachedRaw = raw;
    cached = parse(raw);
  }
  return cached;
}

function subscribe(onChange: () => void) {
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

export function setNumberPreferences(next: Partial<NumberPreferences>) {
  const value = { ...read(), ...next };
  memory = value;
  try {
    localStorage.setItem(KEY, JSON.stringify(value));
    // The saved copy is now the truth again (and other tabs will hear it).
    memory = null;
  } catch {
    // Private browsing: the choice holds for this tab only.
  }
  window.dispatchEvent(new Event(EVENT));
}

/** The reader's number preferences; the defaults on the server and until
 *  hydration, so the first paint matches what the server drew. */
export function useNumberPreferences(): [NumberPreferences, (next: Partial<NumberPreferences>) => void] {
  const prefs = useSyncExternalStore(subscribe, read, () => DEFAULT_NUMBER_PREFERENCES);
  return [prefs, setNumberPreferences];
}
