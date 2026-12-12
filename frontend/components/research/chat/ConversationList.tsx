"use client";

/** The Conversation list (UX3, #84; restyled for ADR-0028): New research, a
 *  search over titles and messages, and the reader's Conversations grouped
 *  Pinned / Today / Last 7 days / Older. Each row has its Company and when it
 *  was last active, and a menu to rename, pin or delete it. Pages load on
 *  demand.
 *
 *  Pins are kept on this device (lib/researchPrefs): the API has no pin. */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ellipsis, Pencil, Pin, PinOff, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import type { Conversation } from "@/lib/api/schema";
import { deleteConversation, listCompanies, listConversations, renameConversation } from "@/lib/api/v1client";
import { formatDateTime, formatRelative } from "@/lib/format";
import { setPinned, usePinnedConversations } from "@/lib/researchPrefs";
import {
  Button,
  Dialog,
  ErrorState,
  IconButton,
  Input,
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  Search,
  Skeleton,
  Tooltip,
  buttonClass,
  cn,
} from "@/components/ui";

export type HistoryGroup = "Today" | "Last 7 days" | "Older";

/** Which group a Conversation falls in, by when it was last active. */
export function historyGroup(updatedAt: string, now: Date = new Date()): HistoryGroup {
  const at = new Date(updatedAt);
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (at >= startOfToday) return "Today";
  const weekAgo = new Date(startOfToday);
  weekAgo.setDate(weekAgo.getDate() - 6);
  return at >= weekAgo ? "Last 7 days" : "Older";
}

export function groupConversations(list: readonly Conversation[], now: Date = new Date()) {
  const groups: { group: HistoryGroup; items: Conversation[] }[] = [];
  for (const c of list) {
    const group = historyGroup(c.updated_at, now);
    const last = groups[groups.length - 1];
    if (last?.group === group) last.items.push(c);
    else groups.push({ group, items: [c] });
  }
  return groups;
}

/** The list with its pinned Conversations lifted into a group of their own,
 *  in the order they were pinned; the rest keep their date groups. */
export function groupWithPins(list: readonly Conversation[], pinned: readonly string[], now: Date = new Date()) {
  const byId = new Map(list.map((c) => [c.conversation_id, c]));
  const pins = pinned.map((id) => byId.get(id)).filter((c): c is Conversation => Boolean(c));
  const held = new Set(pins.map((c) => c.conversation_id));
  const rest = groupConversations(
    list.filter((c) => !held.has(c.conversation_id)),
    now,
  );
  return [...(pins.length ? [{ group: "Pinned" as const, items: pins }] : []), ...rest];
}

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function ConversationList({
  activeId,
  newHref = "/research",
  onNavigate,
}: {
  activeId: string | null;
  newHref?: string;
  /** Called when a row or New research is chosen (closes the narrow drawer). */
  onNavigate?: () => void;
}) {
  const [search, setSearch] = useState("");
  const q = useDebounced(search.trim(), 250);
  const pages = useInfiniteQuery({
    queryKey: ["conversations", "history", q],
    queryFn: ({ pageParam }) => listConversations({ q, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
  });
  // The Companies list names each row's scope; the same query feeds the
  // command palette, so it is usually already loaded.
  const companies = useQuery({ queryKey: ["companies", ""], queryFn: () => listCompanies(), staleTime: 5 * 60_000 });
  const names = useMemo(
    () => new Map((companies.data?.companies ?? []).map((c) => [c.id, c.name])),
    [companies.data],
  );
  const pinned = usePinnedConversations();
  const list = useMemo(() => (pages.data?.pages ?? []).flatMap((p) => p.conversations), [pages.data]);
  const groups = useMemo(() => groupWithPins(list, pinned), [list, pinned]);

  return (
    <nav aria-label="Conversations" className="flex h-full min-h-0 flex-col">
      <div className="flex flex-col gap-2 border-b border-line p-3">
        <Link href={newHref} onClick={onNavigate} className={buttonClass("primary", "md", "w-full")}>
          <Plus aria-hidden="true" className="size-4" />
          New research
        </Link>
        <Search
          value={search}
          onChange={setSearch}
          label="Search conversations"
          placeholder="Search conversations"
          data-page-search=""
        />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-2" aria-busy={pages.isPending || undefined}>
        {pages.isPending ? (
          <div className="flex flex-col gap-4 p-2">
            {[0, 1, 2, 3, 4].map((i) => (
              <div key={i} className="flex flex-col gap-2">
                <Skeleton width={i % 2 ? "70%" : "90%"} />
                <Skeleton width="40%" height="0.75em" />
              </div>
            ))}
          </div>
        ) : null}
        {pages.isError ? (
          <ErrorState
            title="Conversations did not load"
            error={pages.error}
            onRetry={() => void pages.refetch()}
            retrying={pages.isRefetching}
            className="m-1 flex-col"
          />
        ) : null}
        {groups.map(({ group, items }) => (
          <section key={group} aria-label={group} className="mb-3">
            <h2 className="flex items-center gap-1 px-2 py-1 text-xs font-medium text-fg-muted">
              {group === "Pinned" ? <Pin aria-hidden="true" className="size-3" /> : null}
              {group}
            </h2>
            <ul className="flex flex-col gap-px">
              {items.map((c) => (
                <HistoryItem
                  key={c.conversation_id}
                  conversation={c}
                  active={c.conversation_id === activeId}
                  pinned={pinned.includes(c.conversation_id)}
                  names={names}
                  onNavigate={onNavigate}
                />
              ))}
            </ul>
          </section>
        ))}
        {pages.isSuccess && list.length === 0 ? (
          <div className="flex flex-col items-start gap-2 p-2 text-sm text-fg-muted">
            {q ? (
              <>
                <p>No conversation matches “{q}”.</p>
                <Button size="sm" onClick={() => setSearch("")}>
                  Show all conversations
                </Button>
              </>
            ) : (
              <p>No conversations yet. Ask your first question to start one.</p>
            )}
          </div>
        ) : null}
        {pages.hasNextPage ? (
          <Button
            size="sm"
            variant="ghost"
            className="w-full"
            onClick={() => void pages.fetchNextPage()}
            busy={pages.isFetchingNextPage}
            busyLabel="Loading"
          >
            Show older conversations
          </Button>
        ) : null}
      </div>
    </nav>
  );
}

function CompanyChips({ ids, names }: { ids: readonly string[]; names: ReadonlyMap<string, string> }) {
  if (ids.length === 0) return <span className="truncate">All companies</span>;
  const first = names.get(ids[0]);
  if (!first) return <span className="truncate">{ids.length === 1 ? "1 company" : `${ids.length} companies`}</span>;
  return (
    <span className="inline-flex min-w-0 items-center gap-1">
      <span className="truncate rounded-sm bg-surface-2 px-1 text-fg-muted group-data-[active]:bg-surface-1">{first}</span>
      {ids.length > 1 ? <span className="tabular shrink-0">+{ids.length - 1}</span> : null}
    </span>
  );
}

function HistoryItem({
  conversation,
  active,
  pinned,
  names,
  onNavigate,
}: {
  conversation: Conversation;
  active: boolean;
  pinned: boolean;
  names: ReadonlyMap<string, string>;
  onNavigate?: () => void;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(conversation.title);
  const [confirming, setConfirming] = useState(false);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["conversations"] });
  const rename = useMutation({
    mutationFn: (t: string) => renameConversation(conversation.conversation_id, t),
    onSuccess: (c) => {
      setEditing(false);
      queryClient.setQueryData(["conversation", c.conversation_id], c);
      refresh();
    },
  });
  const remove = useMutation({
    mutationFn: () => deleteConversation(conversation.conversation_id),
    onSuccess: () => {
      setConfirming(false);
      setPinned(conversation.conversation_id, false);
      refresh();
      if (active) router.push("/research");
    },
  });
  const name = conversation.title || "Untitled conversation";
  const scopeIds = conversation.company_ids?.length
    ? conversation.company_ids
    : conversation.company_id
      ? [conversation.company_id]
      : [];

  if (editing) {
    return (
      <li>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (title.trim()) rename.mutate(title.trim());
          }}
          className="flex flex-col gap-2 rounded-md bg-surface-2 p-2"
        >
          <label className="sr-only" htmlFor={`rename-${conversation.conversation_id}`}>
            Conversation title
          </label>
          <Input
            id={`rename-${conversation.conversation_id}`}
            value={title}
            maxLength={200}
            autoFocus
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.stopPropagation();
                setEditing(false);
              }
            }}
          />
          <div className="flex gap-2">
            <Button type="submit" size="sm" variant="primary" disabled={!title.trim()} busy={rename.isPending}>
              Save
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </div>
          {rename.isError ? (
            <span role="alert" className="text-xs text-negative">
              {(rename.error as Error).message}
            </span>
          ) : null}
        </form>
      </li>
    );
  }
  return (
    <li
      data-active={active || undefined}
      className={cn(
        "group relative rounded-md",
        active ? "bg-accent-subtle" : "hover:bg-surface-2 focus-within:bg-surface-2",
      )}
    >
      <Tooltip content={name} side="right">
        <Link
          href={`/research/${conversation.conversation_id}`}
          aria-current={active ? "page" : undefined}
          onClick={onNavigate}
          className="focus-ring flex flex-col gap-1 rounded-md py-2 pl-2 pr-8"
        >
          <span className={cn("line-clamp-2 break-words text-sm", active ? "font-medium text-fg" : "text-fg")}>{name}</span>
          <span className="flex min-w-0 items-center gap-2 text-xs text-fg-muted">
            <CompanyChips ids={scopeIds} names={names} />
            <time dateTime={conversation.updated_at} title={formatDateTime(conversation.updated_at)} className="shrink-0">
              {formatRelative(conversation.updated_at)}
            </time>
          </span>
        </Link>
      </Tooltip>
      <Menu>
        <MenuTrigger asChild>
          <IconButton
            label={`Actions for ${name}`}
            size="sm"
            className="absolute right-1 top-1.5 opacity-0 focus-visible:opacity-100 group-focus-within:opacity-100 group-hover:opacity-100 data-[state=open]:opacity-100"
          >
            <Ellipsis aria-hidden="true" className="size-4" />
          </IconButton>
        </MenuTrigger>
        <MenuContent align="end">
          <MenuItem
            icon={<Pencil className="size-3.5" />}
            // After the menu has closed and given focus back, so the field
            // (and the dialog below) take focus last and keep it.
            onSelect={() => {
              setTitle(conversation.title);
              setTimeout(() => setEditing(true), 0);
            }}
          >
            Rename
          </MenuItem>
          <MenuItem
            icon={pinned ? <PinOff className="size-3.5" /> : <Pin className="size-3.5" />}
            onSelect={() => setPinned(conversation.conversation_id, !pinned)}
          >
            {pinned ? "Unpin" : "Pin"}
          </MenuItem>
          <MenuSeparator />
          <MenuItem tone="danger" icon={<Trash2 className="size-3.5" />} onSelect={() => setTimeout(() => setConfirming(true), 0)}>
            Delete
          </MenuItem>
        </MenuContent>
      </Menu>
      <Dialog
        open={confirming}
        onClose={() => setConfirming(false)}
        title="Delete this conversation?"
        footer={
          <>
            <Button onClick={() => setConfirming(false)}>Keep it</Button>
            <Button variant="danger" onClick={() => remove.mutate()} busy={remove.isPending} busyLabel="Deleting">
              Delete
            </Button>
          </>
        }
      >
        <p>
          “{name}” and its messages are deleted. A question still being answered is cancelled. Its runs stay in the
          Audit log.
        </p>
        {remove.isError ? <ErrorState compact title="It was not deleted" error={remove.error} /> : null}
      </Dialog>
    </li>
  );
}
