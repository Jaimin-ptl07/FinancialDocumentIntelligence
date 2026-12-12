"use client";

/** A Company's Activity tab: what happened to its data, newest first, by
 *  day -- who (when known), what, and when.
 *
 *  Two sources, both read-only: the Audit log narrowed to this Company
 *  (uploads, deletions, confirmations, extraction, research), and the
 *  Company's own change record (`/companies/{id}/changes`: its name, CIN,
 *  sector and identifiers, by whoever changed them). */

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Bot, Cog, type LucideIcon, UserRound } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";

import { Segmented } from "@/components/companies/Segmented";
import { Button, buttonClass } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/Feedback";
import { Skeleton } from "@/components/ui/Skeleton";
import type { AuditEvent, ChangeEntry } from "@/lib/api/schema";
import { listAuditEvents, listCompanyChanges } from "@/lib/api/v1client";
import { actionLabel, actorLabel, dayLabel, groupByDay, pathLabel } from "@/lib/audit";
import { formatDateTime, formatRelative } from "@/lib/format";

type Source = "all" | "record";

const SOURCES: readonly { value: Source; label: string }[] = [
  { value: "all", label: "All activity" },
  { value: "record", label: "Record changes" },
];

/** One line of the timeline, whichever source it came from. */
interface Entry {
  id: string;
  occurred_at: string;
  action: string;
  /** What it was done to, in a sentence; may be empty. */
  summary: string;
  actor: string;
  actorKind: "user" | "agent" | "system";
  /** Where in the product it happened: "Reports", "Research". */
  area: string | null;
  href: string | null;
}

const ACTOR_ICON: Record<Entry["actorKind"], LucideIcon> = { user: UserRound, agent: Bot, system: Cog };

/** The Audit log calls a Company's reports "Filings"; this tab is beside the
 *  Reports tab, so it says Reports. */
const areaLabel = (path: string) => (path === "filings" ? "Reports" : pathLabel(path));

const fromAudit = (companyId: string) => (e: AuditEvent): Entry => ({
  id: e.id,
  occurred_at: e.occurred_at,
  // The event's own sentence ("uploaded tcs.pdf as version 2") says more
  // than its action's name; the name stands in when there is none.
  action: e.summary ? e.summary.charAt(0).toUpperCase() + e.summary.slice(1) : actionLabel(e.action),
  summary: "",
  actor: actorLabel(e),
  actorKind: e.actor_kind,
  area: areaLabel(e.path),
  href: `/audit?company=${encodeURIComponent(companyId)}&event=${encodeURIComponent(e.id)}`,
});

/** The Company record's own actions (`CompanyRegistry` in the backend). */
const RECORD_ACTIONS: Readonly<Record<string, string>> = {
  create: "Created the company",
  update: "Updated the company's details",
  add_identifier: "Added an identifier",
  remove_identifier: "Removed an identifier",
};

/** What a record change touched, read off its `detail` without guessing at
 *  keys that are not there. */
export function changeSummary(change: ChangeEntry): string {
  const d = change.detail ?? {};
  const text = (v: unknown) => (typeof v === "string" || typeof v === "number" ? String(v) : null);
  if (change.action === "add_identifier" || change.action === "remove_identifier") {
    return [text(d.type)?.replace(/_/g, " "), text(d.value)].filter(Boolean).join(": ");
  }
  return Object.entries(d)
    .map(([key, value]) => {
      const field = key.replace(/_/g, " ");
      // A correction is recorded as [before, after].
      if (Array.isArray(value) && value.length === 2) {
        const [before, after] = value.map(text);
        if (after !== null) return before === null ? `${field} set to ${after}` : `${field} changed from ${before} to ${after}`;
        return before === null ? field : `${field} cleared (was ${before})`;
      }
      const shown = text(value);
      return shown === null ? field : `${field}: ${shown}`;
    })
    .join("; ");
}

const fromChange = (c: ChangeEntry, index: number): Entry => ({
  id: `${c.at}:${c.action}:${index}`,
  occurred_at: c.at,
  action: RECORD_ACTIONS[c.action] ?? actionLabel(c.action),
  summary: changeSummary(c),
  actor: c.invitee_email,
  actorKind: "user",
  area: null,
  href: null,
});

export function CompanyActivity({ companyId }: { companyId: string }) {
  const [source, setSource] = useState<Source>("all");
  const audit = useInfiniteQuery({
    queryKey: ["audit-events", { company_id: companyId }],
    queryFn: ({ pageParam }) => listAuditEvents({ company_id: companyId }, { cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    enabled: source === "all",
  });
  const changes = useQuery({
    queryKey: ["company-changes", companyId],
    queryFn: () => listCompanyChanges(companyId),
    enabled: source === "record",
  });
  const active = source === "all" ? audit : changes;

  const entries = useMemo<Entry[]>(() => {
    if (source === "all") return (audit.data?.pages ?? []).flatMap((p) => p.events).map(fromAudit(companyId));
    return (changes.data?.changes ?? [])
      .map(fromChange)
      .sort((a, b) => Date.parse(b.occurred_at) - Date.parse(a.occurred_at));
  }, [source, audit.data, changes.data, companyId]);
  const groups = useMemo(() => groupByDay(entries), [entries]);
  const ownOnly = source === "all" && audit.isSuccess && !(audit.data.pages[0]?.all_users ?? false);

  return (
    <section aria-label="Activity" className="flex flex-col gap-6 p-6 lg:p-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h2 className="text-base font-semibold text-fg">Activity</h2>
          <p className="mt-1 text-sm text-fg-muted">
            {source === "all"
              ? "What happened to this company's reports, figures and research, newest first."
              : "Every manual change to this company's name, CIN, sector and identifiers."}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Segmented label="Show" hideLabel value={source} onChange={setSource} options={SOURCES} />
          <Link href={`/audit?company=${encodeURIComponent(companyId)}`} className={buttonClass("secondary")}>
            Open in audit log
          </Link>
        </div>
      </div>

      {active.isError ? (
        <ErrorState
          title="The activity did not load"
          error={active.error}
          onRetry={() => void active.refetch()}
          retrying={active.isRefetching}
        />
      ) : active.isPending ? (
        <div aria-busy="true" className="flex flex-col gap-5">
          <span className="sr-only">Loading activity</span>
          <Skeleton width="5rem" height="1rem" />
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="flex items-start gap-3">
              <Skeleton width="1.75rem" height="1.75rem" />
              <div className="flex flex-1 flex-col gap-2">
                <Skeleton width={i % 2 ? "40%" : "55%"} height="1rem" />
                <Skeleton width="30%" height="0.75rem" />
              </div>
            </div>
          ))}
        </div>
      ) : entries.length === 0 ? (
        <EmptyState
          title={source === "all" ? "Nothing has happened here yet" : "No manual changes yet"}
          description={
            source === "all"
              ? "Uploads, confirmations, extraction runs and research about this company are listed here as they happen."
              : "Edits to this company's name, CIN, sector or identifiers are listed here with who made them."
          }
          action={
            source === "all" ? (
              <Link href={`/companies/${companyId}/reports`} className={buttonClass("primary")}>
                Go to reports
              </Link>
            ) : (
              <Button onClick={() => setSource("all")}>Show all activity</Button>
            )
          }
        />
      ) : (
        <div className="flex max-w-4xl flex-col gap-6">
          {groups.map((g) => (
            <section key={g.day} aria-label={dayLabel(g.day)} className="flex flex-col gap-2">
              <h3 className="text-xs font-medium text-fg-muted">{dayLabel(g.day)}</h3>
              <ol className="rounded-lg border border-line bg-surface-1">
                {g.events.map((e) => (
                  <TimelineItem key={e.id} entry={e} />
                ))}
              </ol>
            </section>
          ))}
          {ownOnly ? (
            <p className="text-xs text-fg-muted">
              These are your own actions. An admin sees everyone&apos;s; the record changes list names whoever made each one.
            </p>
          ) : null}
        </div>
      )}

      {source === "all" && audit.hasNextPage ? (
        <div>
          <Button onClick={() => void audit.fetchNextPage()} busy={audit.isFetchingNextPage} busyLabel="Loading">
            Show older activity
          </Button>
        </div>
      ) : null}
    </section>
  );
}

function TimelineItem({ entry: e }: { entry: Entry }) {
  const Icon = ACTOR_ICON[e.actorKind];
  return (
    <li className="flex items-start gap-3 border-b border-line px-4 py-3 last:border-b-0">
      <span
        aria-hidden="true"
        className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full border border-line bg-surface-2 text-fg-muted"
      >
        <Icon className="size-3.5" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-sm text-fg">
          {e.href ? (
            <Link href={e.href} className="focus-ring rounded-sm font-medium underline-offset-2 hover:underline">
              {e.action}
            </Link>
          ) : (
            <span className="font-medium">{e.action}</span>
          )}
          {e.summary ? <span className="text-fg-muted"> {e.summary}</span> : null}
        </p>
        <p className="mt-0.5 flex flex-wrap gap-x-2 text-xs text-fg-muted">
          <span>{e.actor}</span>
          {e.area ? <span className="text-fg-subtle">{e.area}</span> : null}
        </p>
      </div>
      <time dateTime={e.occurred_at} title={formatDateTime(e.occurred_at)} className="shrink-0 text-xs text-fg-muted">
        {formatRelative(e.occurred_at)}
      </time>
    </li>
  );
}
