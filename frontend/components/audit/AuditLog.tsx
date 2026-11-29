"use client";

/** The Audit log (UX8, #89, ADR-0018): every Audit event the viewer may see
 *  -- their own, or everyone's for an admin -- across Research, Extraction,
 *  Filings and Schema, grouped by day, newest first.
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
import { RunDetail } from "@/components/activity/RunDetail";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { Drawer } from "@/components/ui/Drawer";
import { EmptyState } from "@/components/ui/EmptyState";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import { Skeleton } from "@/components/ui/Skeleton";
import { Table, type Column } from "@/components/ui/Table";

import { AuditEventDetail } from "./AuditEventDetail";

const PAGE = 50;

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

  /** Write the URL: the filters, and what the drawer shows. */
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
  const nextPageError = pages.isFetchNextPageError ? (pages.error as Error | null)?.message ?? null : null;

  // A non-admin never filters by user: a shared admin link drops it.
  useEffect(() => {
    if (knownViewer && !isAdmin && filters.user) go({ ...filters, user: undefined }, { event: eventId, run: runId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [knownViewer, isAdmin, filters.user]);

  const companies = useQuery({ queryKey: ["companies", ""], queryFn: () => listCompanies() });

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

  const columns: Column<AuditEvent>[] = [
    {
      key: "time",
      header: "Time",
      cell: (e) => (
        <time dateTime={e.occurred_at} title={formatStamp(e.occurred_at)} className="data">
          {formatTime(e.occurred_at)}
        </time>
      ),
    },
    { key: "actor", header: "Actor", cell: (e) => actorLabel(e) },
    {
      key: "action",
      header: "Action",
      cell: (e) => (
        <span>
          {actionLabel(e.action)}
          <span style={{ display: "block", fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>{pathLabel(e.path)}</span>
        </span>
      ),
    },
    { key: "subject", header: "Subject", cell: (e) => <SubjectCell event={e} /> },
    {
      key: "summary",
      header: "Summary",
      cell: (e) => (
        <button type="button" className="audit-open" onClick={() => open(e.id)} aria-label={`Details: ${e.summary}`}>
          {e.summary}
        </button>
      ),
    },
  ];

  return (
    <>
      <PageHeader
        eyebrow="Audit log"
        title="Audit log"
        lede={
          isAdmin
            ? "Who did what, and when, across every Invitee: research, extraction runs, filings and schema changes."
            : "What you did, and when: research, extraction runs, filings and schema changes."
        }
      >
        <Button onClick={() => void exportCsv()} busy={exporting} busyLabel="Exporting">
          Export CSV
        </Button>
      </PageHeader>

      <div style={{ padding: "var(--sp-5) var(--sp-8) var(--sp-8)", display: "grid", gap: "var(--sp-5)" }}>
        <form role="search" aria-label="Filter the Audit log" className="audit-filters" onSubmit={(e) => e.preventDefault()}>
          {isAdmin ? (
            <Select label="User" value={filters.user ?? ""} onChange={(e) => setFilter({ user: e.target.value || undefined })}
              options={[{ value: "", label: "Everyone" }, ...users]} />
          ) : null}
          <Select label="Path" value={filters.path ?? ""} onChange={(e) => setFilter({ path: (e.target.value || undefined) as AuditFilters["path"] })}
            options={[{ value: "", label: "All paths" }, ...PATHS]} />
          <Select label="Company" value={filters.company ?? ""} onChange={(e) => setFilter({ company: e.target.value || undefined })}
            options={[
              { value: "", label: "All Companies" },
              ...(companies.data?.companies ?? []).map((c) => ({ value: c.id, label: c.name })),
              ...(filters.company && !companies.data?.companies.some((c) => c.id === filters.company)
                ? [{ value: filters.company, label: filters.company }]
                : []),
            ]} />
          <Select label="Action" value={filters.action ?? ""} onChange={(e) => setFilter({ action: e.target.value || undefined })}
            options={[
              { value: "", label: "All actions" },
              ...ACTION_OPTIONS,
              ...(filters.action && !ACTION_OPTIONS.some((o) => o.value === filters.action)
                ? [{ value: filters.action, label: filters.action }]
                : []),
            ]} />
          <Input label="From" type="date" value={filters.from ?? ""} max={filters.to}
            onChange={(e) => setFilter({ from: e.target.value || undefined })} />
          <Input label="To" type="date" value={filters.to ?? ""} min={filters.from}
            onChange={(e) => setFilter({ to: e.target.value || undefined })} />
          <Input label="Search" type="search" placeholder="Summary or action" value={search}
            onChange={(e) => setSearch(e.target.value)} />
          {hasFilters(filters) ? (
            <div style={{ alignSelf: "end" }}>
              <Button variant="ghost" size="sm" onClick={() => { setSearch(""); go({}); }}>Clear filters</Button>
            </div>
          ) : null}
        </form>

        {exported ? (
          <p role="status" style={{ fontSize: "var(--text-sm)" }}>
            {exported.truncated
              ? "The export stopped at the API's limit of 50,000 events: narrow the filters to export the rest."
              : "Exported every event that matches these filters."}
          </p>
        ) : null}
        {exportError ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{exportError}</p> : null}

        {pages.isPending ? (
          <div aria-busy="true" aria-label="Loading the Audit log" style={{ display: "grid", gap: "var(--sp-3)" }}>
            {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} height="2rem" />)}
          </div>
        ) : pages.isError ? (
          <div role="alert" style={{ display: "grid", gap: "var(--sp-2)" }}>
            <p style={{ fontSize: "var(--text-sm)" }}>{(pages.error as Error).message}</p>
            <div><Button size="sm" onClick={() => void pages.refetch()}>Try again</Button></div>
          </div>
        ) : events.length === 0 ? (
          <EmptyState
            eyebrow="Audit log"
            title={hasFilters(filters) ? "Nothing matches these filters" : "Nothing recorded yet"}
            description={
              hasFilters(filters)
                ? "Widen the date range or clear a filter."
                : "Research questions, extraction runs, filings and schema changes appear here as they happen."
            }
            action={hasFilters(filters) ? <Button size="sm" onClick={() => { setSearch(""); go({}); }}>Clear filters</Button> : undefined}
          />
        ) : (
          <>
            {groups.map((g) => (
              <section key={g.day} aria-label={g.label} style={{ display: "grid", gap: "var(--sp-2)" }}>
                <h2 className="eyebrow">{g.label}</h2>
                <Table caption={`Audit events, ${g.label}`} columns={columns} rows={g.events} rowKey={(e) => e.id} />
              </section>
            ))}
            <div className="flex" style={{ justifyContent: "center", alignItems: "center", gap: "var(--sp-3)" }}>
              {pages.hasNextPage ? (
                <Button onClick={() => void pages.fetchNextPage()} busy={pages.isFetchingNextPage} busyLabel="Loading">
                  Load more
                </Button>
              ) : (
                <span style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>The beginning of the log.</span>
              )}
              {nextPageError ? <span role="alert" style={{ fontSize: "var(--text-sm)" }}>{nextPageError}</span> : null}
            </div>
          </>
        )}
      </div>

      {eventId ? (
        <Drawer open onClose={close} title="Audit event">
          <AuditEventDetail eventId={eventId} />
        </Drawer>
      ) : runId ? (
        <Drawer open onClose={close} title="Agent run">
          <RunLink runId={runId} />
        </Drawer>
      ) : null}
    </>
  );
}

/** The subject, linked to its screen (never once the action removed it). */
function SubjectCell({ event }: { event: AuditEvent }) {
  const href = subjectHref(event);
  const label = storedSubjectLabel(event);
  return (
    <span>
      <span style={{ display: "block", fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>
        {subjectTypeLabel(event.subject_type)}
      </span>
      {href ? <Link href={href}>{label}</Link> : label}
    </span>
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
