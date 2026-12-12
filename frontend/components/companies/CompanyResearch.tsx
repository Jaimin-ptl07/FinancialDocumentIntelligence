"use client";

/** A Company's Research tab: the reader's conversations whose scope includes
 *  this Company, newest first, each opening in Research, and a way to start
 *  one about it. */

import { useInfiniteQuery } from "@tanstack/react-query";
import { MessagesSquare, Plus } from "lucide-react";
import Link from "next/link";
import { useMemo } from "react";

import { Button, buttonClass } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/Feedback";
import { Skeleton } from "@/components/ui/Skeleton";
import { listConversations } from "@/lib/api/v1client";
import { formatDateTime, formatRelative } from "@/lib/format";

export function CompanyResearch({ companyId }: { companyId: string }) {
  const pages = useInfiniteQuery({
    queryKey: ["conversations", "company", companyId],
    queryFn: ({ pageParam }) => listConversations({ companyId, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
  });
  const list = useMemo(() => (pages.data?.pages ?? []).flatMap((p) => p.conversations), [pages.data]);
  const start = `/research?company=${encodeURIComponent(companyId)}`;

  return (
    <section aria-label="Research about this company" className="flex flex-col gap-6 p-6 lg:p-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h2 className="text-base font-semibold text-fg">Research</h2>
          <p className="mt-1 text-sm text-fg-muted">
            Your conversations about this company. Every figure in an answer cites the page it came from.
          </p>
        </div>
        {list.length > 0 ? (
          <Link href={start} className={buttonClass("secondary")}>
            <Plus aria-hidden="true" className="size-4" />
            New research
          </Link>
        ) : null}
      </div>

      {pages.isError ? (
        <ErrorState
          title="The conversations did not load"
          error={pages.error}
          onRetry={() => void pages.refetch()}
          retrying={pages.isRefetching}
        />
      ) : pages.isPending ? (
        <div aria-busy="true" className="flex flex-col gap-4 rounded-lg border border-line bg-surface-1 p-4">
          <span className="sr-only">Loading conversations</span>
          {[0, 1, 2, 3].map((i) => (
            <Skeleton key={i} height="1.25rem" width={i % 2 ? "55%" : "80%"} />
          ))}
        </div>
      ) : list.length === 0 ? (
        <EmptyState
          title="No research about this company yet"
          description="Ask a question about its reports. Answers use only figures that were verified against the source."
          action={
            <Link href={start} className={buttonClass("primary")}>
              <Plus aria-hidden="true" className="size-4" />
              New research
            </Link>
          }
        />
      ) : (
        <ul className="rounded-lg border border-line bg-surface-1">
          {list.map((c) => {
            const others = (c.company_ids ?? []).length - 1;
            return (
              <li key={c.conversation_id} className="flex items-center gap-3 border-b border-line px-4 py-3 last:border-b-0 hover:bg-surface-2">
                <MessagesSquare aria-hidden="true" className="size-4 shrink-0 text-fg-subtle" />
                <div className="min-w-0 flex-1">
                  <Link
                    href={`/research/${c.conversation_id}`}
                    className="focus-ring block truncate rounded-sm text-sm font-medium text-fg underline-offset-2 hover:underline"
                  >
                    {c.title || "Untitled conversation"}
                  </Link>
                  <p className="tabular mt-0.5 text-xs text-fg-muted">
                    {c.messages} {c.messages === 1 ? "message" : "messages"}
                    {others > 0 ? `, with ${others} other ${others === 1 ? "company" : "companies"}` : ""}
                  </p>
                </div>
                <span className="shrink-0 text-xs text-fg-muted" title={formatDateTime(c.updated_at)}>
                  {formatRelative(c.updated_at)}
                </span>
              </li>
            );
          })}
        </ul>
      )}

      {pages.hasNextPage ? (
        <div>
          <Button onClick={() => void pages.fetchNextPage()} busy={pages.isFetchingNextPage} busyLabel="Loading">
            Show older conversations
          </Button>
        </div>
      ) : null}
    </section>
  );
}
