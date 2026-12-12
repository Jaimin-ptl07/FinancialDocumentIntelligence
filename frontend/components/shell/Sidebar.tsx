"use client";

/** The sidebar (ADR-0028): the Workspace switcher, the grouped navigation
 *  (Analyze, Data and -- for an admin -- Configure) and the account menu.
 *  It collapses to a 56px icon rail; below 1280px it starts that way until
 *  the analyst chooses. Collapsed, every link keeps its name (hidden text)
 *  and gains a tooltip. */

import { useQuery } from "@tanstack/react-query";
import { Check, ChevronsUpDown, Keyboard, Layers, LogOut, PanelLeftClose, PanelLeftOpen, UserRound } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { type ReactElement, useId } from "react";

import {
  Menu,
  MenuContent,
  MenuItem,
  MenuLabel,
  MenuRadioGroup,
  MenuRadioItem,
  MenuSeparator,
  MenuTrigger,
} from "@/components/ui/Menu";
import { Tooltip } from "@/components/ui/Tooltip";
import { listWorkspaces } from "@/lib/api/v1client";
import { MONEY_SCALES, type MoneyScale } from "@/lib/format";
import { useRegistryAccess } from "@/lib/llmRegistry";
import { isActive, navGroupsFor } from "@/lib/navigation";
import { useNumberPreferences } from "@/lib/preferences";
import { type Theme, useRailPreference, useTheme } from "@/lib/theme";
import { companiesHref, rememberWorkspace, useRememberedWorkspace } from "@/lib/workspace";

const ROW =
  "transition-ui focus-ring flex h-8 w-full items-center gap-2 rounded-md px-2 text-sm text-fg-muted " +
  "hover:bg-surface-2 hover:text-fg rail-collapsed:justify-center rail-collapsed:px-0";

/** A tooltip only while the rail is collapsed: expanded, the label is
 *  already on screen. */
function RailTip({ show, label, shortcut, children }: { show: boolean; label: string; shortcut?: readonly string[]; children: ReactElement }) {
  return show ? (
    <Tooltip content={label} shortcut={shortcut} side="right">
      {children}
    </Tooltip>
  ) : (
    children
  );
}

/** `onSignOut` is supplied by the AuthGate; without it (tests, or a shell
 *  rendered outside the gate) there is no session to end. */
export function Sidebar({ onSignOut, onShowShortcuts }: { onSignOut?: () => void; onShowShortcuts?: () => void } = {}) {
  const pathname = usePathname();
  const [rail, collapsed, toggleRail] = useRailPreference();
  const navId = useId();
  const { isAdmin } = useRegistryAccess();
  const groups = navGroupsFor(isAdmin);
  const tips = collapsed === true;
  const toggleLabel = collapsed ? "Expand navigation" : "Collapse navigation";

  return (
    <aside
      data-sidebar=""
      data-collapsed={rail === null ? undefined : String(rail === "collapsed")}
      className="sidebar sticky top-0 z-(--z-rail) flex h-dvh w-(--rail-w) shrink-0 flex-col border-r border-line bg-surface-1 rail-collapsed:w-(--rail-w-collapsed)"
    >
      <div className="flex h-(--chrome-h) shrink-0 items-center border-b border-line px-2">
        <WorkspaceSwitcher pathname={pathname} tips={tips} />
      </div>

      <nav aria-label="Sections" id={navId} className="flex-1 overflow-y-auto px-2 py-3">
        {groups.map((group, i) => (
          <NavSection key={group.label} label={group.label} first={i === 0}>
            {group.items.map((s) => {
              const active = isActive(pathname, s.href);
              const Icon = s.icon;
              return (
                <li key={s.href}>
                  <RailTip show={tips} label={s.label}>
                    <Link
                      href={s.href}
                      aria-current={active ? "page" : undefined}
                      className={`${ROW} aria-[current=page]:bg-surface-2 aria-[current=page]:font-medium aria-[current=page]:text-fg`}
                    >
                      <Icon aria-hidden="true" className="size-4 shrink-0" />
                      <span className="truncate rail-collapsed:sr-only">{s.label}</span>
                    </Link>
                  </RailTip>
                </li>
              );
            })}
          </NavSection>
        ))}
      </nav>

      <div className="flex shrink-0 items-center gap-1 border-t border-line p-2 rail-collapsed:flex-col">
        <AccountMenu onSignOut={onSignOut} onShowShortcuts={onShowShortcuts} tips={tips} />
        <RailTip show label={toggleLabel} shortcut={["["]}>
          <button
            type="button"
            aria-controls={navId}
            aria-expanded={collapsed === null ? undefined : !collapsed}
            aria-label={toggleLabel}
            onClick={toggleRail}
            className="transition-ui focus-ring flex size-8 shrink-0 items-center justify-center rounded-md text-fg-muted hover:bg-surface-2 hover:text-fg"
          >
            {collapsed ? <PanelLeftOpen aria-hidden="true" className="size-4" /> : <PanelLeftClose aria-hidden="true" className="size-4" />}
          </button>
        </RailTip>
      </div>
    </aside>
  );
}

function NavSection({ label, first, children }: { label: string; first: boolean; children: React.ReactNode }) {
  const id = useId();
  return (
    <div role="group" aria-labelledby={id} className={first ? undefined : "mt-4 rail-collapsed:mt-2 rail-collapsed:border-t rail-collapsed:border-line rail-collapsed:pt-2"}>
      <div id={id} className="mb-1 px-2 text-xs font-medium text-fg-subtle rail-collapsed:sr-only">
        {label}
      </div>
      <ul className="flex flex-col gap-0.5">{children}</ul>
    </div>
  );
}

/** Workspaces narrow the Companies list; they never gate it. Choosing one
 *  opens Companies filtered to it, from anywhere, and is remembered. */
function WorkspaceSwitcher({ pathname, tips }: { pathname: string; tips: boolean }) {
  const router = useRouter();
  const search = useSearchParams();
  const remembered = useRememberedWorkspace();
  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: listWorkspaces });
  const list = workspaces.data?.workspaces ?? [];
  const inUrl = pathname === "/companies" ? search.get("workspace") : null;
  const currentId = inUrl ?? remembered;
  const current = list.find((w) => w.id === currentId);
  const name = current?.name ?? "All companies";

  const choose = (id: string | null) => {
    rememberWorkspace(id);
    router.push(companiesHref(id));
  };

  return (
    <Menu>
      <RailTip show={tips} label={`Workspace: ${name}`}>
        <MenuTrigger asChild>
          <button type="button" aria-label={`Workspace: ${name}`} className={`${ROW} h-9 text-fg`}>
            <span aria-hidden="true" className="flex size-6 shrink-0 items-center justify-center rounded-md bg-accent text-accent-fg">
              <Layers className="size-3.5" />
            </span>
            <span className="min-w-0 flex-1 truncate text-left font-medium rail-collapsed:hidden">{name}</span>
            <ChevronsUpDown aria-hidden="true" className="size-3.5 shrink-0 text-fg-subtle rail-collapsed:hidden" />
          </button>
        </MenuTrigger>
      </RailTip>
      <MenuContent className="w-60">
        <MenuLabel>Workspace</MenuLabel>
        <WorkspaceItem selected={!current} onSelect={() => choose(null)}>
          All companies
        </WorkspaceItem>
        {list.map((w) => (
          <WorkspaceItem key={w.id} selected={w.id === current?.id} onSelect={() => choose(w.id)}>
            {w.name}
          </WorkspaceItem>
        ))}
        {list.length === 0 && !workspaces.isPending ? (
          <p className="px-2 py-1.5 text-xs text-fg-muted">
            A workspace is a saved group of companies. Create one from the Companies page.
          </p>
        ) : null}
      </MenuContent>
    </Menu>
  );
}

function WorkspaceItem({ selected, onSelect, children }: { selected: boolean; onSelect: () => void; children: React.ReactNode }) {
  return (
    <MenuItem onSelect={onSelect} aria-current={selected ? "true" : undefined}>
      <span className="flex items-center justify-between gap-2">
        <span className="truncate">{children}</span>
        {selected ? <Check aria-hidden="true" className="size-3.5 shrink-0 text-accent" /> : null}
      </span>
    </MenuItem>
  );
}

const SCALE_LABELS: Record<MoneyScale, string> = { crore: "₹ Crore", lakh: "₹ Lakh", million: "₹ Million" };

/** The signed-in user's menu: appearance, how figures print, the shortcut
 *  list and sign-out. The API has no "who am I" (see PLAN, Backend asks), so
 *  the button reads "Account" rather than a name. */
function AccountMenu({ onSignOut, onShowShortcuts, tips }: { onSignOut?: () => void; onShowShortcuts?: () => void; tips: boolean }) {
  const [theme, setTheme] = useTheme();
  const [numbers, setNumbers] = useNumberPreferences();
  return (
    <Menu>
      <RailTip show={tips} label="Account">
        <MenuTrigger asChild>
          <button type="button" aria-label="Account" className={`${ROW} min-w-0 flex-1 rail-collapsed:size-8 rail-collapsed:flex-none`}>
            <span aria-hidden="true" className="flex size-6 shrink-0 items-center justify-center rounded-full bg-surface-2 text-fg-muted">
              <UserRound className="size-3.5" />
            </span>
            <span aria-hidden="true" className="min-w-0 flex-1 truncate text-left rail-collapsed:hidden">
              Account
            </span>
          </button>
        </MenuTrigger>
      </RailTip>
      <MenuContent side="top" className="w-56">
        <MenuLabel>Theme</MenuLabel>
        <MenuRadioGroup value={theme ?? ""} onValueChange={(v) => setTheme(v as Theme)}>
          <MenuRadioItem value="light">Light</MenuRadioItem>
          <MenuRadioItem value="dark">Dark</MenuRadioItem>
        </MenuRadioGroup>
        <MenuSeparator />
        <MenuLabel>Show figures in</MenuLabel>
        <MenuRadioGroup value={numbers.scale} onValueChange={(v) => setNumbers({ scale: v as MoneyScale })}>
          {(Object.keys(MONEY_SCALES) as MoneyScale[]).map((scale) => (
            <MenuRadioItem key={scale} value={scale}>
              {SCALE_LABELS[scale]}
            </MenuRadioItem>
          ))}
        </MenuRadioGroup>
        {onShowShortcuts ? (
          <>
            <MenuSeparator />
            <MenuItem icon={<Keyboard className="size-4" />} shortcut={["?"]} onSelect={onShowShortcuts}>
              Keyboard shortcuts
            </MenuItem>
          </>
        ) : null}
        {onSignOut ? (
          <>
            <MenuSeparator />
            <MenuItem icon={<LogOut className="size-4" />} onSelect={onSignOut}>
              Sign out
            </MenuItem>
          </>
        ) : null}
      </MenuContent>
    </Menu>
  );
}
