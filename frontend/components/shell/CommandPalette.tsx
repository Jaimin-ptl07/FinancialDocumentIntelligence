"use client";

/** The command palette (⌘K / Ctrl+K): one field that reaches every Company,
 *  Conversation, Report and section, and the few actions worth a shortcut.
 *
 *  Companies and Conversations are searched by the server (so a ticker, an
 *  ISIN or an alias finds its Company); sections, actions and Reports are
 *  matched here. Nothing is fetched until the palette is first opened. */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Command } from "cmdk";
import { Building2, FileText, Keyboard, MessageSquare, MessageSquarePlus, Moon, PanelLeft, Search, Sun } from "lucide-react";
import { useRouter } from "next/navigation";
import { type ReactNode, useDeferredValue, useState } from "react";

import { Shortcut } from "@/components/ui/Kbd";
import { listDocuments } from "@/lib/api";
import { listCompanies, listConversations } from "@/lib/api/v1client";
import { formatRelative } from "@/lib/format";
import { useRegistryAccess } from "@/lib/llmRegistry";
import { navGroupsFor } from "@/lib/navigation";
import { useTheme } from "@/lib/theme";

const ITEM =
  "flex h-9 cursor-default select-none items-center gap-2.5 rounded-md px-2.5 text-sm text-fg " +
  "data-[selected=true]:bg-surface-2 data-[disabled=true]:text-fg-subtle";

const matches = (text: string | null | undefined, q: string) => !q || (text ?? "").toLowerCase().includes(q.toLowerCase());

export function CommandPalette({
  open,
  onClose,
  onShowShortcuts,
  onToggleSidebar,
}: {
  open: boolean;
  onClose: () => void;
  onShowShortcuts: () => void;
  onToggleSidebar: () => void;
}) {
  // Mounted only while open, so the field starts empty each time.
  return open ? <Palette onClose={onClose} onShowShortcuts={onShowShortcuts} onToggleSidebar={onToggleSidebar} /> : null;
}

function Palette({
  onClose,
  onShowShortcuts,
  onToggleSidebar,
}: {
  onClose: () => void;
  onShowShortcuts: () => void;
  onToggleSidebar: () => void;
}) {
  const router = useRouter();
  const [theme, setTheme] = useTheme();
  const { isAdmin } = useRegistryAccess();
  const [text, setText] = useState("");
  const q = useDeferredValue(text.trim());

  const companies = useQuery({
    queryKey: ["companies", q],
    queryFn: () => listCompanies(q),
    placeholderData: keepPreviousData,
  });
  const conversations = useQuery({
    queryKey: ["conversations", "palette", q],
    queryFn: () => listConversations({ q, limit: 6 }),
    placeholderData: keepPreviousData,
  });
  // Reports are matched by file name, and only once there is something to
  // match: the list is long and a bare palette has better things to show.
  const documents = useQuery({
    queryKey: ["documents", "palette"],
    queryFn: () => listDocuments(200, 0),
    enabled: q.length > 0,
    staleTime: 60_000,
  });

  const go = (href: string) => () => {
    onClose();
    router.push(href);
  };
  const run = (action: () => void) => () => {
    onClose();
    action();
  };

  const sections = navGroupsFor(isAdmin)
    .flatMap((g) => g.items)
    .filter((s) => matches(s.label, q));
  const actions: { id: string; label: string; icon: ReactNode; shortcut?: readonly string[]; onSelect: () => void }[] = [
    { id: "new-research", label: "Start new research", icon: <MessageSquarePlus className="size-4" />, shortcut: ["N"], onSelect: go("/research") },
    {
      id: "theme",
      label: theme === "dark" ? "Switch to light theme" : "Switch to dark theme",
      icon: theme === "dark" ? <Sun className="size-4" /> : <Moon className="size-4" />,
      onSelect: run(() => setTheme(theme === "dark" ? "light" : "dark")),
    },
    { id: "sidebar", label: "Collapse or expand the sidebar", icon: <PanelLeft className="size-4" />, shortcut: ["["], onSelect: run(onToggleSidebar) },
    { id: "shortcuts", label: "Show keyboard shortcuts", icon: <Keyboard className="size-4" />, shortcut: ["?"], onSelect: run(onShowShortcuts) },
  ].filter((a) => matches(a.label, q));

  const companyRows = (companies.data?.companies ?? []).slice(0, q ? 8 : 5);
  const conversationRows = (conversations.data?.conversations ?? []).slice(0, q ? 6 : 4);
  const reportRows = q ? (documents.data?.documents ?? []).filter((d) => matches(d.filename, q)).slice(0, 5) : [];
  const searching = companies.isFetching || conversations.isFetching;
  const nothing =
    !searching && sections.length + actions.length + companyRows.length + conversationRows.length + reportRows.length === 0;

  return (
    <Command.Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
      label="Search and jump to"
      shouldFilter={false}
      loop
      overlayClassName="ui-scrim"
      contentClassName="cmdk-panel"
    >
      <div className="flex items-center gap-2.5 border-b border-line px-3.5">
        <Search aria-hidden="true" className="size-4 shrink-0 text-fg-subtle" />
        <Command.Input
          value={text}
          onValueChange={setText}
          placeholder="Search companies, research, reports…"
          className="h-12 w-full bg-transparent text-base text-fg outline-none placeholder:text-fg-subtle"
        />
        <Shortcut keys={["Esc"]} />
      </div>
      <Command.List className="overflow-y-auto p-1.5">
        {nothing ? (
          <Command.Empty className="px-3 py-8 text-center text-sm text-fg-muted">
            Nothing matches “{q}”. Try a company name, a ticker or a word from a question you asked.
          </Command.Empty>
        ) : null}

        {companyRows.length > 0 ? (
          <Command.Group heading="Companies">
            {companyRows.map((c) => (
              <Command.Item key={c.id} value={`company-${c.id}`} onSelect={go(`/companies/${c.id}`)} className={ITEM}>
                <Building2 aria-hidden="true" className="size-4 shrink-0 text-fg-muted" />
                <span className="truncate">{c.name}</span>
                {c.sector ? <span className="ml-auto shrink-0 text-xs text-fg-subtle">{c.sector}</span> : null}
              </Command.Item>
            ))}
          </Command.Group>
        ) : null}

        {conversationRows.length > 0 ? (
          <Command.Group heading={q ? "Research" : "Recent research"}>
            {conversationRows.map((c) => (
              <Command.Item key={c.conversation_id} value={`conversation-${c.conversation_id}`} onSelect={go(`/research/${c.conversation_id}`)} className={ITEM}>
                <MessageSquare aria-hidden="true" className="size-4 shrink-0 text-fg-muted" />
                <span className="truncate">{c.title}</span>
                <span className="ml-auto shrink-0 text-xs text-fg-subtle">{formatRelative(c.updated_at)}</span>
              </Command.Item>
            ))}
          </Command.Group>
        ) : null}

        {reportRows.length > 0 ? (
          <Command.Group heading="Reports">
            {reportRows.map((d) => (
              <Command.Item key={d.id} value={`report-${d.id}`} onSelect={go(`/documents/${d.id}`)} className={ITEM}>
                <FileText aria-hidden="true" className="size-4 shrink-0 text-fg-muted" />
                <span className="truncate">{d.filename ?? "Report"}</span>
              </Command.Item>
            ))}
          </Command.Group>
        ) : null}

        {actions.length > 0 ? (
          <Command.Group heading="Actions">
            {actions.map((a) => (
              <Command.Item key={a.id} value={`action-${a.id}`} onSelect={a.onSelect} className={ITEM}>
                <span aria-hidden="true" className="flex size-4 shrink-0 items-center justify-center text-fg-muted">
                  {a.icon}
                </span>
                <span className="truncate">{a.label}</span>
                {a.shortcut ? <Shortcut keys={a.shortcut} className="ml-auto" /> : null}
              </Command.Item>
            ))}
          </Command.Group>
        ) : null}

        {sections.length > 0 ? (
          <Command.Group heading="Go to">
            {sections.map((s) => {
              const Icon = s.icon;
              return (
                <Command.Item key={s.href} value={`section-${s.href}`} onSelect={go(s.href)} className={ITEM}>
                  <Icon aria-hidden="true" className="size-4 shrink-0 text-fg-muted" />
                  <span className="truncate">{s.label}</span>
                </Command.Item>
              );
            })}
          </Command.Group>
        ) : null}
      </Command.List>
    </Command.Dialog>
  );
}
