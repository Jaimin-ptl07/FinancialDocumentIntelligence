"use client";

/** The app-wide keyboard shortcuts (ADR-0028). One listener, owned by the
 *  shell; a shortcut never fires while the analyst is typing or a dialog is
 *  open, except the command palette's own, which works from anywhere. */

import { useEffect, useRef, useSyncExternalStore } from "react";

export interface ShortcutHandlers {
  onPalette: () => void;
  onSearch: () => void;
  onNewResearch: () => void;
  onHelp: () => void;
  onToggleSidebar: () => void;
}

/** True while the focus is somewhere that takes text. */
export function isTyping(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  if (tag !== "INPUT") return false;
  const type = (target as HTMLInputElement).type;
  return !["checkbox", "radio", "button", "submit", "range", "file"].includes(type);
}

const modalOpen = () => document.querySelector('[role="dialog"][aria-modal="true"]') !== null;

/** Focus the page's own search field (marked `data-page-search`) if it has
 *  one on screen. */
export function focusPageSearch(): boolean {
  const field = Array.from(document.querySelectorAll<HTMLInputElement>("[data-page-search]")).find(
    (el) => !el.disabled && el.getClientRects().length > 0,
  );
  if (!field) return false;
  field.focus();
  field.select?.();
  return true;
}

export function useGlobalShortcuts(handlers: ShortcutHandlers) {
  const latest = useRef(handlers);
  useEffect(() => {
    latest.current = handlers;
  });

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const h = latest.current;
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        h.onPalette();
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey || e.defaultPrevented) return;
      if (isTyping(e.target) || modalOpen()) return;
      switch (e.key) {
        case "/":
          e.preventDefault();
          h.onSearch();
          break;
        case "n":
        case "N":
          e.preventDefault();
          h.onNewResearch();
          break;
        case "?":
          e.preventDefault();
          h.onHelp();
          break;
        case "[":
          e.preventDefault();
          h.onToggleSidebar();
          break;
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);
}

const noop = () => () => undefined;
const readMod = () => (/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl");

/** The platform's command key as printed: ⌘ on a Mac, Ctrl elsewhere (and
 *  on the server, which cannot know). */
export const useModKey = () => useSyncExternalStore(noop, readMod, () => "Ctrl");

/** Every shortcut, for the help dialog and for tooltips. `mod` stands for
 *  the platform's command key. */
export const SHORTCUTS: readonly { keys: readonly string[]; does: string; group: string }[] = [
  { group: "Anywhere", keys: ["mod", "K"], does: "Search and jump to anything" },
  { group: "Anywhere", keys: ["/"], does: "Search this page" },
  { group: "Anywhere", keys: ["N"], does: "Start new research" },
  { group: "Anywhere", keys: ["["], does: "Collapse or expand the sidebar" },
  { group: "Anywhere", keys: ["?"], does: "Show these shortcuts" },
  { group: "Anywhere", keys: ["Esc"], does: "Close a panel, menu or dialog" },
  { group: "Tables", keys: ["J"], does: "Next row" },
  { group: "Tables", keys: ["K"], does: "Previous row" },
  { group: "Tables", keys: ["Enter"], does: "Open the row" },
  { group: "Research", keys: ["Enter"], does: "Send the question" },
  { group: "Research", keys: ["Shift", "Enter"], does: "New line" },
] as const;
