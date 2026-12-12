"use client";

/** The Audit log (UX8, #89, ADR-0018): every Audit event the viewer may see
 *  -- their own, or everyone's for an admin -- across Research, Extraction,
 *  Filings and Schema, as a timeline grouped by day, newest first.
 *
 *  - The URL is the state: every filter, and the open event (`?event=`) or
 *    Agent run (`?run=`), live in the query string, so a view can be
 *    shared. `/audit?run=<id>` (where the retired `/activity/<id>`
 *    redirects) opens the event that started that run, or the run alone
 *    when it has no event (a legacy `/ask` run).
 *  - Older events load a page at a time ("Load more"), never a full reload.
 *  - Export downloads the current filter as CSV, and says when the API cut
 *    it short (`X-Audit-Truncated`).
 *  - Only an admin (the list's `all_users`) is offered the user filter. */

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Bot, ChevronRight, Download, Server, User, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import {
  ACTION_OPTIONS,
  PATHS,
  actionLabel,
  actorLabel,
  apiParams,
  eventForRun,
  filterCount,
  filtersFromSearch,
  formatStamp,
  formatTime,
  groupByDay,
  hasFilters,
  pathLabel,
  searchFromFilters,
  storedSubjectLabel,
  subjectHref,
  subjectTypeLabel,
  type AuditFilters,
} from "@/lib/audit";
import type { AuditEvent } from "@/lib/api/schema";
import { exportAuditEvents, listAuditEvents, listCompanies } from "@/lib/api/v1client";
import { formatRelative } from "@/lib/format";
import { RunDetail } from "@/components/activity/RunDetail";
import { Button } from "@/components/ui/Button";
import { cn } from "@/components/ui/cn";
import { Combobox } from "@/components/ui/Combobox";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState, PageTitle } from "@/components/ui/Feedback";
import { Input } from "@/components/ui/Input";
import { Search } from "@/components/ui/Search";
import { Select } from "@/components/ui/Select";
import { Sheet } from "@/components/ui/Sheet";
import { Skeleton } from "@/components/ui/Skeleton";
import { StatusPill } from "@/components/ui/StatusPill";

import { AuditEventDetail } from "./AuditEventDetail";

const PAGE = 50;

/** One timeline row: time, actor, what happened, the thing it happened to. */
const ROW = "grid grid-cols-[5.5rem_minmax(0,13rem)_minmax(0,1.5fr)_minmax(0,1fr)_1rem] items-start gap-x-4 px-4";

const ACTOR_ICON: Record<string, LucideIcon> = { user: User, agent: Bot, system: Server };

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function AuditLog() {
  const router = useRouter();
  const params = useSearchParams();
  const query = params.toString();
  const filters = useMemo(() => filtersFromSearch(new URLSearchParams(query)), [query]);
  const eventId = params.get("event");
  const runId = params.get("run");

  /** Write the URL: the filters, and what the sheet shows. */
  const go = (next: AuditFilters, open: { event?: string | null; run?: string | null } = {}) => {
    const search = searchFromFilters(next, { event: open.event, run: open.run });
    router.replace(search ? `/audit?${search}` : "/audit", { scroll: false });
  };
  const setFilter = (patch: Partial<AuditFilters>) => go({ ...filters, ...patch });

  // Free text is typed locally and written to the URL once typing pauses.
  const [search, setSearch] = useState(filters.q ?? "");
  const [seenQ, setSeenQ] = useState(filters.q ?? "");
  if ((filters.q ?? "") !== seenQ) {
    // The URL changed under us (back, a shared link): follow it.
    setSeenQ(filters.q ?? "");
    setSearch(filters.q ?? "");
  }
  const typed = useDebounced(search.trim(), 300);
  useEffect(() => {
    if (typed !== (filters.q ?? "")) go({ ...filters, q: typed || undefined }, { event: eventId, run: runId });
    // Only a pause in typing writes the URL.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typed]);

  const api = useMemo(() => apiParams(filters), [filters]);
  const pages = useInfiniteQuery({
    queryKey: ["audit-events", api],
    queryFn: ({ pageParam }) => listAuditEvents(api, { cursor: pageParam, limit: PAGE }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
  });
  const events = useMemo(() => (pages.data?.pages ?? []).flatMap((p) => p.events), [pages.data]);
  const groups = useMemo(() => groupByDay(events), [events]);
  const isAdmin = pages.data?.pages[0]?.all_users ?? false;
  const knownViewer = pages.isSuccess;
  const nextPageError = pages.isFetchNextPageError ? (pages.error as Error | null) : null;

  // A non-admin never filters by user: a shared admin link drops it.
  useEffect(() => {
    if (knownViewer && !isAdmin && filters.user) go({ ...filters, user: undefined }, { event: eventId, run: runId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [knownViewer, isAdmin, filters.user]);

  const companies = useQuery({ queryKey: ["companies", ""], queryFn: () => listCompanies() });
  const companyOptions = useMemo(() => {
    const known = (companies.data?.companies ?? []).map((c) => ({ value: c.id, label: c.name }));
    // A shared link may name a Company this list does not hold: keep it selectable.
    if (filters.company && !known.some((c) => c.value === filters.company)) {
      known.push({ value: filters.company, label: filters.company });
    }
    return known;
  }, [companies.data, filters.company]);

  // The users an admin can pick: everyone seen so far, plus the chosen one.
  const users = useMemo(() => {
    const seen = new Map<string, string>();
    for (const e of events) if (e.user_id) seen.set(e.user_id, e.user_email ?? e.user_id);
    if (filters.user && !seen.has(filters.user)) seen.set(filters.user, filters.user);
    return [...seen].map(([value, label]) => ({ value, label })).sort((a, b) => a.label.localeCompare(b.label));
  }, [events, filters.user]);

  const [exporting, setExporting] = useState(false);
  const [exported, setExported] = useState<{ truncated: boolean } | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const exportCsv = async () => {
    setExporting(true);
    setExportError(null);
    try {
      const out = await exportAuditEvents(api);
      const url = URL.createObjectURL(out.blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = out.filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setExported({ truncated: out.truncated });
    } catch (err) {
      setExportError((err as Error).message);
    } finally {
      setExporting(false);
    }
  };

  const open = (id: string) => go(filters, { event: id });
  const close = () => go(filters);
  const clear = () => {
    setSearch("");
    go({});
  };
  const active = filterCount(filters);
  const today = groups[0]?.label === "Today" ? groups[0].day : null;

  return (
    <>
      <div className="flex flex-col gap-6 p-6 lg:p-8">
        <PageTitle
          title="Audit log"
          description={
            isAdmin
              ? "Who did what, and when, across everyone: research, extraction runs, filings and schema changes."
              : "What you did, and when: research, extraction runs, filings and schema changes."
          }
          actions={
            <Button onClick={() => void exportCsv()} busy={exporting} busyLabel="Exporting">
              <Download aria-hidden="true" className="size-3.5" />
              Export CSV
            </Button>
          }
        />

        <form
          role="search"
          aria-label="Filter the audit log"
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => e.preventDefault()}
        >
          <Search
            className="w-64"
            label="Search"
            placeholder="Search summaries and actions"
            value={search}
            onChange={setSearch}
            shortcut={["/"]}
            data-page-search=""
          />
          {isAdmin ? (
            <div className="w-44">
              <Select
                label="User"
                hideLabel
                value={filters.user ?? ""}
                onChange={(e) => setFilter({ user: e.target.value || undefined })}
                options={[{ value: "", label: "Everyone" }, ...users]}
              />
            </div>
          ) : null}
          <div className="w-40">
            <Select
              label="Path"
              hideLabel
              value={filters.path ?? ""}
              onChange={(e) => setFilter({ path: (e.target.value || undefined) as AuditFilters["path"] })}
              options={[{ value: "", label: "All paths" }, ...PATHS]}
            />
          </div>
          <Combobox
            className="w-52"
            label="Company"
            placeholder="All companies"
            searchPlaceholder="Find a company"
            options={companyOptions}
            loading={companies.isPending}
            value={filters.company ?? null}
            onChange={(company) => setFilter({ company: company ?? undefined })}
          />
          <div className="w-52">
            <Select
              label="Action"
              hideLabel
              value={filters.action ?? ""}
              onChange={(e) => setFilter({ action: e.target.value || undefined })}
              options={[
                { value: "", label: "All actions" },
                ...ACTION_OPTIONS,
                ...(filters.action && !ACTION_OPTIONS.some((o) => o.value === filters.action)
                  ? [{ value: filters.action, label: filters.action }]
                  : []),
              ]}
            />
          </div>
          <label className="flex items-center gap-2 text-xs font-medium text-fg-muted">
            From
            <span className="block w-36">
              <Input
                type="date"
                value={filters.from ?? ""}
                max={filters.to}
                onChange={(e) => setFilter({ from: e.target.value || undefined })}
              />
            </span>
          </label>
          <label className="flex items-center gap-2 text-xs font-medium text-fg-muted">
            To
            <span className="block w-36">
              <Input
                type="date"
                value={filters.to ?? ""}
                min={filters.from}
                onChange={(e) => setFilter({ to: e.target.value || undefined })}
              />
            </span>
          </label>
          {active > 0 ? (
            <Button variant="ghost" size="sm" onClick={clear}>
              Clear filters
              <span className="tabular text-fg-muted">({active})</span>
            </Button>
          ) : null}
        </form>

        {exported ? (
          <p role="status" className="text-sm text-fg-muted">
            {exported.truncated
              ? "The export stopped at the API's limit of 50,000 events: narrow the filters to export the rest."
              : "Exported every event that matches these filters."}
          </p>
        ) : null}
        {exportError ? <ErrorState compact title="The export failed" error={exportError} onRetry={() => void exportCsv()} /> : null}

        {pages.isPending ? (
          <div aria-busy="true" aria-label="Loading the audit log" className="flex flex-col gap-3">
            <Skeleton width="6rem" height="1rem" />
            <div className="rounded-lg border border-line bg-surface-1">
              {Array.from({ length: 7 }, (_, i) => (
                <div key={i} className={cn(ROW, "border-b border-line py-3 last:border-b-0")}>
                  <Skeleton width="3rem" />
                  <Skeleton width="80%" />
                  <Skeleton width={i % 2 ? "70%" : "90%"} />
                  <Skeleton width="60%" />
                  <span />
                </div>
              ))}
            </div>
          </div>
        ) : pages.isError ? (
          <ErrorState
            title="The audit log did not load"
            error={pages.error}
            onRetry={() => void pages.refetch()}
            retrying={pages.isRefetching}
          />
        ) : events.length === 0 ? (
          <EmptyState
            title={hasFilters(filters) ? "Nothing matches these filters" : "Nothing recorded yet"}
            description={
              hasFilters(filters)
                ? "Widen the date range or clear a filter."
                : "Research questions, extraction runs, filings and schema changes appear here as they happen."
            }
            action={
              hasFilters(filters) ? (
                <Button size="sm" onClick={clear}>
                  Clear filters
                </Button>
              ) : undefined
            }
          />
        ) : (
          <>
            <div aria-hidden="true" className={cn(ROW, "-mb-3 text-xs font-medium text-fg-muted")}>
              <span>Time</span>
              <span>Actor</span>
              <span>Action</span>
              <span>Entity</span>
              <span />
            </div>
            {groups.map((g) => (
              <section key={g.day} aria-label={g.label} className="flex flex-col gap-2">
                <h2 className="flex items-baseline gap-2 text-sm font-semibold text-fg">
                  {g.label}
                  <span className="tabular text-xs font-normal text-fg-muted">
                    {g.events.length} {g.events.length === 1 ? "event" : "events"}
                  </span>
                </h2>
                <ol aria-label={`Audit events, ${g.label}`} className="rounded-lg border border-line bg-surface-1">
                  {g.events.map((e) => (
                    <Entry key={e.id} event={e} selected={e.id === eventId} relative={g.day === today} onOpen={() => open(e.id)} />
                  ))}
                </ol>
              </section>
            ))}
            <div className="flex flex-col items-center gap-3">
              {nextPageError ? (
                <ErrorState
                  compact
                  title="Older events did not load"
                  error={nextPageError}
                  onRetry={() => void pages.fetchNextPage()}
                />
              ) : pages.hasNextPage ? (
                <Button onClick={() => void pages.fetchNextPage()} busy={pages.isFetchingNextPage} busyLabel="Loading">
                  Load more
                </Button>
              ) : (
                <span className="text-xs text-fg-muted">The beginning of the log.</span>
              )}
            </div>
          </>
        )}
      </div>

      {eventId ? (
        <Sheet open size="lg" onClose={close} title="Audit event">
          <AuditEventDetail eventId={eventId} />
        </Sheet>
      ) : runId ? (
        <Sheet open size="lg" onClose={close} title="Agent run">
          <RunLink runId={runId} />
        </Sheet>
      ) : null}
    </>
  );
}

/** One event on the timeline. The summary is the button that opens its
 *  detail; a click anywhere else on the row does the same for the mouse. */
function Entry({
  event: e,
  selected,
  relative,
  onOpen,
}: {
  event: AuditEvent;
  selected: boolean;
  /** Print the relative time under the clock time. Today it adds something
   *  ("25 minutes ago"); on older days the day heading already says it. The
   *  exact moment is on hover either way. */
  relative: boolean;
  onOpen: () => void;
}) {
  const Icon = ACTOR_ICON[e.actor_kind] ?? User;
  const href = subjectHref(e);
  const label = storedSubjectLabel(e);
  return (
    <li
      aria-current={selected ? "true" : undefined}
      onClick={(click) => {
        if ((click.target as HTMLElement).closest("a, button")) return;
        onOpen();
      }}
      className={cn(
        ROW,
        "group/entry transition-ui cursor-pointer border-b border-line py-2.5 text-sm last:border-b-0 hover:bg-surface-2",
        "first:rounded-t-lg last:rounded-b-lg",
        selected && "bg-accent-subtle hover:bg-accent-subtle",
      )}
    >
      <div className="min-w-0">
        <time dateTime={e.occurred_at} title={formatStamp(e.occurred_at)} className="tabular block text-fg">
          {formatTime(e.occurred_at)}
        </time>
        {relative ? <span className="block truncate text-xs text-fg-muted">{formatRelative(e.occurred_at)}</span> : null}
      </div>
      <div className="flex min-w-0 items-start gap-2">
        <Icon aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-fg-subtle" />
        <span className="min-w-0 break-words text-fg">{actorLabel(e)}</span>
      </div>
      <div className="min-w-0">
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="font-medium text-fg">{actionLabel(e.action)}</span>
          <StatusPill>{pathLabel(e.path)}</StatusPill>
        </p>
        <button
          type="button"
          onClick={onOpen}
          aria-label={`Details: ${e.summary}`}
          className="transition-ui focus-ring mt-0.5 block max-w-full rounded-sm text-left text-fg-muted break-words hover:text-fg"
        >
          {e.summary}
        </button>
      </div>
      <div className="min-w-0">
        <span className="block text-xs text-fg-muted">{subjectTypeLabel(e.subject_type)}</span>
        {href ? (
          <Link href={href} className="transition-ui focus-ring rounded-sm break-words text-accent hover:text-accent-hover hover:underline">
            {label}
          </Link>
        ) : (
          <span className="break-words text-fg">{label}</span>
        )}
      </div>
      <ChevronRight
        aria-hidden="true"
        className={cn("mt-0.5 size-4 text-fg-subtle opacity-0 transition-ui group-hover/entry:opacity-100", selected && "opacity-100")}
      />
    </li>
  );
}

/** `/audit?run=<id>`: the event that started the run (or the oldest about
 *  it), else the run alone -- a legacy `/ask` run has no Audit event. */
function RunLink({ runId }: { runId: string }) {
  const about = useQuery({
    queryKey: ["audit-events", "run", runId],
    queryFn: () => listAuditEvents({ agent_run_id: runId }, { limit: 50 }),
  });
  if (about.isPending) return <Skeleton height="6rem" />;
  const event = about.isSuccess ? eventForRun(about.data.events) : null;
  if (event) return <AuditEventDetail eventId={event.id} />;
  return <RunDetail runId={runId} />;
}
