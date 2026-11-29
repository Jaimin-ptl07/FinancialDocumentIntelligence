"use client";

/** The history rail (UX3, #84): New research, a search over titles and
 *  messages, and the Invitee's Conversations grouped Today / Last 7 days /
 *  Older, each renameable and deletable. Pages load on demand. */

import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import type { Conversation } from "@/lib/api/schema";
import { deleteConversation, listConversations, renameConversation } from "@/lib/api/v1client";
import { Dialog } from "@/components/ui";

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
}: {
  activeId: string | null;
  newHref?: string;
}) {
  const [search, setSearch] = useState("");
  const q = useDebounced(search.trim(), 250);
  const pages = useInfiniteQuery({
    queryKey: ["conversations", "history", q],
    queryFn: ({ pageParam }) => listConversations({ q, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
  });
  const list = useMemo(() => (pages.data?.pages ?? []).flatMap((p) => p.conversations), [pages.data]);
  const groups = useMemo(() => groupConversations(list), [list]);

  return (
    <nav aria-label="Conversation history" className="chat-history">
      <div className="chat-history-head">
        <Link href={newHref} className="btn btn-primary" style={{ width: "100%", justifyContent: "center" }}>
          New research
        </Link>
        <label className="sr-only" htmlFor="chat-history-search">
          Search conversations
        </label>
        <input
          id="chat-history-search"
          type="search"
          className="input"
          placeholder="Search conversations"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      <div className="chat-history-body">
        {pages.isError ? <p role="alert" className="chat-small">{(pages.error as Error).message}</p> : null}
        {groups.map(({ group, items }) => (
          <section key={group} aria-label={group}>
            <h2 className="eyebrow chat-history-group">{group}</h2>
            <ul>
              {items.map((c) => (
                <HistoryItem key={c.conversation_id} conversation={c} active={c.conversation_id === activeId} />
              ))}
            </ul>
          </section>
        ))}
        {pages.isSuccess && list.length === 0 ? (
          <p className="chat-small chat-muted">{q ? "No conversation matches." : "No conversations yet."}</p>
        ) : null}
        {pages.hasNextPage ? (
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={() => void pages.fetchNextPage()}
            disabled={pages.isFetchingNextPage}
          >
            {pages.isFetchingNextPage ? "Loading" : "Older conversations"}
          </button>
        ) : null}
      </div>
    </nav>
  );
}

function HistoryItem({ conversation, active }: { conversation: Conversation; active: boolean }) {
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
      refresh();
      if (active) router.push("/research");
    },
  });

  if (editing) {
    return (
      <li className="chat-history-item">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (title.trim()) rename.mutate(title.trim());
          }}
          className="chat-history-rename"
        >
          <label className="sr-only" htmlFor={`rename-${conversation.conversation_id}`}>
            Conversation title
          </label>
          <input
            id={`rename-${conversation.conversation_id}`}
            className="input"
            value={title}
            maxLength={200}
            autoFocus
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") setEditing(false);
            }}
          />
          <button type="submit" className="btn btn-sm btn-primary" disabled={!title.trim() || rename.isPending}>
            Save
          </button>
          {rename.isError ? <span role="alert">{(rename.error as Error).message}</span> : null}
        </form>
      </li>
    );
  }
  return (
    <li className="chat-history-item" data-active={active || undefined}>
      <Link href={`/research/${conversation.conversation_id}`} aria-current={active ? "page" : undefined}>
        {conversation.title || "Untitled conversation"}
      </Link>
      <span className="chat-history-tools">
        <button
          type="button"
          className="btn btn-sm btn-ghost"
          aria-label={`Rename ${conversation.title}`}
          onClick={() => {
            setTitle(conversation.title);
            setEditing(true);
          }}
        >
          <span aria-hidden="true">✎</span>
        </button>
        <button
          type="button"
          className="btn btn-sm btn-ghost"
          aria-label={`Delete ${conversation.title}`}
          onClick={() => setConfirming(true)}
        >
          <span aria-hidden="true">×</span>
        </button>
      </span>
      <Dialog
        open={confirming}
        onClose={() => setConfirming(false)}
        title="Delete this conversation?"
        footer={
          <>
            <button type="button" className="btn" onClick={() => setConfirming(false)}>
              Keep it
            </button>
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => remove.mutate()}
              disabled={remove.isPending}
            >
              {remove.isPending ? "Deleting" : "Delete"}
            </button>
          </>
        }
      >
        <p>
          “{conversation.title}” and its messages are deleted. A question still being answered is
          cancelled. Its runs stay in the Audit log.
        </p>
        {remove.isError ? <p role="alert">{(remove.error as Error).message}</p> : null}
      </Dialog>
    </li>
  );
}
