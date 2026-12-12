"use client";

/** The Companies list's state that lives in the address, so a link (or a
 *  reload) shows the same list: `?q=` the search, `?sector=`, `?fy=`,
 *  `?status=` the filters, `?preview=` the Company whose preview is open,
 *  and `?workspace=` (which the sidebar's switcher writes too).
 *
 *  The page answers at once from its own state and rewrites the address in
 *  place (`history.replaceState`, which the App Router follows without a
 *  round trip). When the address changes from outside -- the sidebar, a link,
 *  Back -- the state takes the address's word. */

import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import type { ExtractionState } from "@/components/ui/StatusPill";
import { rememberWorkspace, useRememberedWorkspace } from "@/lib/workspace";
import { isExtractionState } from "./data";

export interface ListFilters {
  sector: string | null;
  fy: string | null;
  status: ExtractionState | null;
  preview: string | null;
}

const SEARCH_DELAY = 250;

interface FromAddress extends ListFilters {
  q: string;
}

function read(search: { get(name: string): string | null }): FromAddress {
  const status = search.get("status");
  return {
    q: (search.get("q") ?? "").trim(),
    sector: search.get("sector") || null,
    fy: search.get("fy") || null,
    status: isExtractionState(status) ? status : null,
    preview: search.get("preview") || null,
  };
}

/** Rewrite the address in place, keeping every param this page does not own. */
function writeAddress(change: Record<string, string | null>) {
  const params = new URLSearchParams(window.location.search);
  for (const [name, value] of Object.entries(change)) {
    if (value) params.set(name, value);
    else params.delete(name);
  }
  const query = params.toString();
  const next = `${window.location.pathname}${query ? `?${query}` : ""}`;
  if (next !== `${window.location.pathname}${window.location.search}`) window.history.replaceState(null, "", next);
}

export function useListParams() {
  const search = useSearchParams();
  const address = search.toString();
  const [seen, setSeen] = useState(address);
  const [initial] = useState(() => read(search));
  const [filters, setFilters] = useState<ListFilters>(initial);
  /** What is typed, and what has been asked for (the same, a moment later). */
  const [text, setText] = useState(initial.q);
  const [q, setQ] = useState(initial.q);

  // The address moved. If it no longer says what this page says, someone
  // else moved it: follow.
  if (address !== seen) {
    setSeen(address);
    const from = read(search);
    const same =
      from.q === q &&
      from.sector === filters.sector &&
      from.fy === filters.fy &&
      from.status === filters.status &&
      from.preview === filters.preview;
    if (!same) {
      setFilters(from);
      setText(from.q);
      setQ(from.q);
    }
  }

  useEffect(() => {
    const trimmed = text.trim();
    if (trimmed === q) return;
    const timer = setTimeout(() => setQ(trimmed), SEARCH_DELAY);
    return () => clearTimeout(timer);
  }, [text, q]);

  useEffect(() => {
    writeAddress({ q: q || null, sector: filters.sector, fy: filters.fy, status: filters.status, preview: filters.preview });
  }, [q, filters]);

  // The Workspace: the address's, else the one remembered from last time.
  const remembered = useRememberedWorkspace();
  const workspaceId = search.get("workspace") ?? remembered;
  const setWorkspace = useCallback((id: string | null) => {
    rememberWorkspace(id);
    writeAddress({ workspace: id });
  }, []);

  const set = useCallback((change: Partial<ListFilters>) => setFilters((now) => ({ ...now, ...change })), []);
  const clear = useCallback(() => {
    setFilters((now) => ({ sector: null, fy: null, status: null, preview: now.preview }));
    setText("");
    setQ("");
  }, []);

  return { filters, set, text, setText, q, clear, workspaceId, setWorkspace };
}
