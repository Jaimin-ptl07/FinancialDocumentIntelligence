"use client";

/** The frame around every signed-in page (ADR-0028): sidebar, top bar, the
 *  command palette and the app-wide keyboard shortcuts. */

import { useRouter } from "next/navigation";
import { type ReactNode, useState } from "react";

import { focusPageSearch, useGlobalShortcuts } from "@/lib/shortcuts";
import { useRailPreference } from "@/lib/theme";
import { CommandPalette } from "./CommandPalette";
import { ShortcutsDialog } from "./ShortcutsDialog";
import { Sidebar } from "./Sidebar";
import { TopBar } from "./TopBar";

export function AppShell({ onSignOut, children }: { onSignOut?: () => void; children: ReactNode }) {
  const router = useRouter();
  const [palette, setPalette] = useState(false);
  const [shortcuts, setShortcuts] = useState(false);
  const [, , toggleSidebar] = useRailPreference();

  useGlobalShortcuts({
    onPalette: () => setPalette((open) => !open),
    onSearch: () => {
      if (!focusPageSearch()) setPalette(true);
    },
    onNewResearch: () => router.push("/research"),
    onHelp: () => setShortcuts(true),
    onToggleSidebar: toggleSidebar,
  });

  return (
    <div className="flex min-h-dvh">
      <a
        href="#main"
        className="focus-ring sr-only rounded-md bg-surface-3 px-3 py-2 text-sm text-fg shadow-pop focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-(--z-toast)"
      >
        Skip to content
      </a>
      <Sidebar onSignOut={onSignOut} onShowShortcuts={() => setShortcuts(true)} />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar onOpenPalette={() => setPalette(true)} />
        <main id="main" tabIndex={-1} className="min-w-0 flex-1 outline-none">
          {children}
        </main>
      </div>
      <CommandPalette
        open={palette}
        onClose={() => setPalette(false)}
        onShowShortcuts={() => setShortcuts(true)}
        onToggleSidebar={toggleSidebar}
      />
      <ShortcutsDialog open={shortcuts} onClose={() => setShortcuts(false)} />
    </div>
  );
}
