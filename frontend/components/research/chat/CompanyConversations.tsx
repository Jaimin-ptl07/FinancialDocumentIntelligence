"use client";

/** A Company's Research tab (UX3, #84): the Invitee's Conversations whose
 *  scope includes this Company -- and only those -- newest first, each
 *  opening at `/research/[id]`, plus a way to start one about it. */

import { useInfiniteQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useMemo } from "react";

import { listConversations } from "@/lib/api/v1client";
import { EmptyState, buttonClass } from "@/components/ui";

export function CompanyConversations({ companyId }: { companyId: string }) {
  const pages = useInfiniteQuery({
    queryKey: ["conversations", "company", companyId],
    queryFn: ({ pageParam }) => listConversations({ companyId, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
  });
  const list = useMemo(() => (pages.data?.pages ?? []).flatMap((p) => p.conversations), [pages.data]);
  const start = `/research?company=${encodeURIComponent(companyId)}`;

  return (
    <section aria-label="Research about this Company" className="chat-company">
      <div className="chat-company-head">
        <h2 className="display" style={{ fontSize: "var(--text-md)" }}>
          Research
        </h2>
        <Link href={start} className={buttonClass("primary", "sm")}>
          New research about this company
        </Link>
      </div>
      {pages.isError ? <p role="alert">{(pages.error as Error).message}</p> : null}
      {pages.isSuccess && list.length === 0 ? (
        <EmptyState
          title="No research about this company yet"
          description="Ask a question about its filings; FDI answers only with figures it has verified."
          action={
            <Link href={start} className={buttonClass("secondary")}>
              Ask a question
            </Link>
          }
        />
      ) : (
        <ul className="chat-company-list">
          {list.map((c) => (
            <li key={c.conversation_id}>
              <Link href={`/research/${c.conversation_id}`}>{c.title || "Untitled conversation"}</Link>
              <span className="data chat-muted">
                {c.messages} messages · {new Date(c.updated_at).toLocaleDateString()}
                {(c.company_ids ?? []).length > 1 ? ` · ${(c.company_ids ?? []).length} companies` : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
      {pages.hasNextPage ? (
        <button
          type="button"
          className="btn btn-sm btn-ghost"
          onClick={() => void pages.fetchNextPage()}
          disabled={pages.isFetchingNextPage}
        >
          Older conversations
        </button>
      ) : null}
    </section>
  );
}
