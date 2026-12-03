"use client";

/** The navigation rail (#82, ADR-0017): exactly four sections -- Companies,
 *  Research, Schemas & Extraction, Audit log -- plus the Workspace switcher,
 *  the theme toggle and the user menu. Collapsible to glyphs; on a tablet it
 *  starts collapsed, on a phone it is a scrolling top bar. The operator
 *  screens (filings ledger, add a filing, extraction schema, Quality,
 *  Costing) are gone from the navigation; their old addresses redirect.
 *  An admin also sees "Prompts & models" (R6) after the four. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import { Select } from "@/components/ui/Select";
import { listWorkspaces } from "@/lib/api/v1client";
import { useRegistryAccess } from "@/lib/llmRegistry";
import { ADMIN_SECTIONS, SECTIONS, isActive } from "@/lib/navigation";
import { useRailPreference, useTheme } from "@/lib/theme";

/** `onSignOut` is supplied by the AuthGate; without it (tests, or a shell
 *  rendered outside the gate) there is no session to end and no user menu. */
export function Spine({ onSignOut }: { onSignOut?: () => void } = {}) {
  const pathname = usePathname();
  const [rail, collapsed, toggleRail] = useRailPreference();
  const navId = useId();
  const { isAdmin } = useRegistryAccess();
  const sections = isAdmin ? [...SECTIONS, ...ADMIN_SECTIONS] : SECTIONS;

  return (
    <aside className="spine" data-collapsed={rail === null ? undefined : String(rail === "collapsed")}>
      <div className="spine-brand">
        <div className="spine-label" style={{ minWidth: 0 }}>
          <div className="eyebrow">Financial document</div>
          <div className="display" style={{ fontSize: "var(--text-md)", marginTop: "var(--sp-1)" }}>
            Intelligence
          </div>
        </div>
        <Button
          variant="ghost"
          size="sm"
          className="spine-collapse"
          aria-controls={navId}
          aria-expanded={collapsed === null ? undefined : !collapsed}
          aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
          title={collapsed ? "Expand navigation" : "Collapse navigation"}
          onClick={toggleRail}
        >
          <span aria-hidden="true">{collapsed ? "»" : "«"}</span>
        </Button>
      </div>

      <nav aria-label="Sections" id={navId}>
        <ul className="spine-nav">
          {sections.map((s) => {
            const active = isActive(pathname, s.href);
            return (
              <li key={s.href}>
                <Link href={s.href} aria-current={active ? "page" : undefined} className="spine-link" title={s.label}>
                  <span className="spine-glyph" aria-hidden="true">
                    {s.glyph}
                  </span>
                  <span className="spine-label">{s.label}</span>
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>

      <WorkspaceSwitcher pathname={pathname} />

      <div className="spine-foot">
        <ThemeToggle />
        {onSignOut ? <UserMenu onSignOut={onSignOut} /> : null}
      </div>
    </aside>
  );
}

/** Workspaces narrow the Companies list; they never gate it. Choosing one
 *  opens Companies filtered to it, from anywhere. */
function WorkspaceSwitcher({ pathname }: { pathname: string }) {
  const router = useRouter();
  const search = useSearchParams();
  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: listWorkspaces });
  const list = workspaces.data?.workspaces ?? [];
  if (list.length === 0) return null;
  const current = pathname === "/companies" ? (search.get("workspace") ?? "") : "";
  return (
    <div className="spine-workspace spine-hide-collapsed">
      <Select
        label="Workspace"
        value={current}
        onChange={(e) => router.push(e.target.value ? `/companies?workspace=${e.target.value}` : "/companies")}
        options={[{ value: "", label: "Every Company" }, ...list.map((w) => ({ value: w.id, label: w.name }))]}
      />
    </div>
  );
}

function ThemeToggle() {
  const [theme, setTheme] = useTheme();
  // Neutral pre-hydration: the server cannot know the visitor's saved
  // preference or OS setting, so it cannot know which way this switches.
  const label =
    theme === null ? "Toggle theme" : theme === "dark" ? "Switch to light mode" : "Switch to dark mode";
  return (
    <Button
      variant="ghost"
      size="sm"
      onClick={() => theme && setTheme(theme === "dark" ? "light" : "dark")}
      disabled={theme === null}
      aria-label={label}
      title={theme === null ? undefined : label}
      style={{ justifyContent: "flex-start" }}
    >
      {/* Text glyphs, not an icon font, like every other mark in the app. */}
      <span className="spine-glyph" aria-hidden="true">
        {theme === null ? "◐" : theme === "dark" ? "☀" : "☾"}
      </span>
      <span className="spine-label" aria-hidden="true">
        {theme === "dark" ? "Light mode" : "Dark mode"}
      </span>
    </Button>
  );
}

/** The signed-in Invitee's menu: Escape or a click outside closes it, and
 *  Escape returns focus to the button. */
function UserMenu({ onSignOut }: { onSignOut: () => void }) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const menuId = useId();

  useEffect(() => {
    if (!open) return;
    menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        button.current?.focus();
      }
    };
    const onPointer = (e: MouseEvent) => {
      const target = e.target as Node;
      if (!menu.current?.contains(target) && !button.current?.contains(target)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onPointer);
    };
  }, [open]);

  return (
    <div style={{ position: "relative" }}>
      <Button
        ref={button}
        variant="ghost"
        size="sm"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label="Account"
        title="Account"
        onClick={() => setOpen((o) => !o)}
        style={{ justifyContent: "flex-start", width: "100%" }}
      >
        <span className="spine-glyph" aria-hidden="true">
          ◉
        </span>
        <span className="spine-label" aria-hidden="true">
          Account
        </span>
      </Button>
      {open ? (
        <div
          ref={menu}
          id={menuId}
          role="menu"
          aria-label="Account"
          className="ui-menu"
          style={{ bottom: "100%", left: 0 }}
        >
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              setOpen(false);
              onSignOut();
            }}
          >
            Sign out
          </button>
        </div>
      ) : null}
    </div>
  );
}
