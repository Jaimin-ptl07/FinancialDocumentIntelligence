"use client";

/** The theme toggle's state, and the navigation rail's collapse preference:
 *  two small client-only preferences kept in localStorage and on <html>/the
 *  rail as attributes.
 *
 *  Both use useSyncExternalStore, not useState+useEffect: its
 *  getServerSnapshot slot lets a component say "the server cannot know this;
 *  render `null` there" without an effect-driven setState after mount (which
 *  the lint config rejects: react-hooks/set-state-in-effect) and without a
 *  hydration mismatch for every visitor whose real preference differs from
 *  the server's guess. The value only changes through the setters below, so
 *  the subscribe/dispatch pair exists to tell React to re-read it. */

import { useSyncExternalStore } from "react";

export type Theme = "light" | "dark";

const THEME_KEY = "fdi-theme";
const THEME_CHANGE_EVENT = "fdi-theme-change";

function readTheme(): Theme {
  const attr = document.documentElement.getAttribute("data-theme");
  if (attr === "light" || attr === "dark") return attr;
  if (typeof window.matchMedia !== "function") return "light";
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function subscribe(event: string) {
  return (onChange: () => void) => {
    window.addEventListener(event, onChange);
    return () => window.removeEventListener(event, onChange);
  };
}

function save(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Private browsing / quota: the choice stays live for this tab, it just
    // won't survive a reload. Not worth surfacing over a cosmetic preference.
  }
}

const subscribeTheme = subscribe(THEME_CHANGE_EVENT);

/** `null` until hydrated (the server cannot know the visitor's theme). */
export function useTheme(): [Theme | null, (next: Theme) => void] {
  const theme = useSyncExternalStore(subscribeTheme, readTheme, () => null);
  const setTheme = (next: Theme) => {
    document.documentElement.setAttribute("data-theme", next);
    save(THEME_KEY, next);
    window.dispatchEvent(new Event(THEME_CHANGE_EVENT));
  };
  return [theme, setTheme];
}

const RAIL_KEY = "fdi-rail";
const RAIL_CHANGE_EVENT = "fdi-rail-change";
export type RailPreference = "collapsed" | "expanded";

// Mirrors the saved value, so the toggle still works for this tab when
// localStorage is unavailable.
let railMemory: RailPreference | null = null;

function readRail(): RailPreference | null {
  try {
    const v = localStorage.getItem(RAIL_KEY);
    if (v === "collapsed" || v === "expanded") return v;
  } catch {
    // fall through to the in-memory choice
  }
  return railMemory;
}

const subscribeRail = subscribe(RAIL_CHANGE_EVENT);

// Below this the sidebar starts as an icon rail (ADR-0028).
const WIDE = "(min-width: 1280px)";

function subscribeWide(onChange: () => void) {
  if (typeof window.matchMedia !== "function") return () => undefined;
  const query = window.matchMedia(WIDE);
  query.addEventListener?.("change", onChange);
  return () => query.removeEventListener?.("change", onChange);
}

const readWide = () => typeof window.matchMedia === "function" && window.matchMedia(WIDE).matches;

/** The rail's saved preference (`null` while none is saved: CSS then decides
 *  by width -- expanded on a wide screen, an icon rail below 1280px), whether it is
 *  collapsed right now (`null` before hydration), and the toggle. */
export function useRailPreference(): [RailPreference | null, boolean | null, () => void] {
  const pref = useSyncExternalStore(subscribeRail, readRail, () => null);
  const wide = useSyncExternalStore<boolean | null>(subscribeWide, readWide, () => null);
  const collapsed = pref ? pref === "collapsed" : wide === null ? null : !wide;
  const toggle = () => {
    railMemory = collapsed ? "expanded" : "collapsed";
    // The stylesheet reads the choice from <html> (set before first paint by
    // the layout's script for a returning visitor).
    document.documentElement.setAttribute("data-rail", railMemory);
    save(RAIL_KEY, railMemory);
    window.dispatchEvent(new Event(RAIL_CHANGE_EVENT));
  };
  return [pref, collapsed, toggle];
}
