"use client";

/** The bar above every page: where you are (breadcrumbs) and the way to
 *  anywhere else (the search button opens the command palette). */

import { Search } from "lucide-react";

import { Shortcut } from "@/components/ui/Kbd";
import { useModKey } from "@/lib/shortcuts";
import { Breadcrumbs } from "./Breadcrumbs";

export function TopBar({ onOpenPalette }: { onOpenPalette: () => void }) {
  const mod = useModKey();
  return (
    <header className="sticky top-0 z-(--z-rail) flex h-(--chrome-h) shrink-0 items-center gap-4 border-b border-line bg-canvas px-4 lg:px-6">
      <div className="min-w-0 flex-1">
        <Breadcrumbs />
      </div>
      <button
        type="button"
        onClick={onOpenPalette}
        aria-label="Search and jump to"
        aria-keyshortcuts="Control+K Meta+K"
        className="transition-ui focus-ring flex h-8 w-8 shrink-0 items-center justify-center gap-2 rounded-md border border-line bg-surface-1 text-sm text-fg-muted hover:border-line-strong hover:text-fg md:w-72 md:justify-start md:px-2.5"
      >
        <Search aria-hidden="true" className="size-4 shrink-0" />
        <span className="hidden flex-1 truncate text-left md:inline">Search companies, research…</span>
        <Shortcut keys={[mod, "K"]} className="hidden md:inline-flex" />
      </button>
    </header>
  );
}
