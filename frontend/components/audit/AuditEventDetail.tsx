"use client";

/** One Audit event in the Audit log's side sheet (UX8, #89): who did what and
 *  when, its subject as it is now (a gone subject keeps its stored label and
 *  loses its link), and what the event is about in full:
 *
 *  - a research question or Approval: the Agent run -- question, scope,
 *    Approvals (who, when, decision), and the run itself through RunDetail
 *    (plan, tasks, tool calls, answer and citations, duration and spend);
 *  - an Extraction run: its schema and version, filings and counts;
 *  - an Extracted value review: the decision, value and note;
 *  - a schema publish: the diff to the previous version;
 *  - a filing upload, deletion or link change: before and after;
 *  - anything else: the fields the event recorded, as written.
 *
 *  A diff marks what was removed with "−" in the negative tone and what was
 *  added with "+" in the positive tone: the sign carries the meaning, the
 *  colour only repeats it. */

import { useQuery } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import {
  actionLabel,
  actorLabel,
  changeKind,
  detailKeyLabel,
  filingChanges,
  formatStamp,
  pathLabel,
  storedSubjectLabel,
  subjectHref,
  subjectTypeLabel,
} from "@/lib/audit";
import { auditRunSummary, type AuditEventDetail as Detail, type AuditRunSummary } from "@/lib/api/schema";
import { getAuditEvent, getSchemaVersionDiff, listCompanies } from "@/lib/api/v1client";
import { duration, formatRelative } from "@/lib/format";
import { RunDetail } from "@/components/activity/RunDetail";
import { cn } from "@/components/ui/cn";
import { CopyButton } from "@/components/ui/CopyButton";
import { ErrorState } from "@/components/ui/Feedback";
import { SkeletonText } from "@/components/ui/Skeleton";
import { type PillTone, StatusPill } from "@/components/ui/StatusPill";

type Dict = Record<string, unknown>;

const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

const LINK = "transition-ui focus-ring rounded-sm text-accent hover:text-accent-hover hover:underline";
const MUTED = "text-sm text-fg-muted";

/** A detail value as text: lists joined, objects as compact JSON. */
function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) return value.length ? value.map(show).join(", ") : "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="flex flex-col gap-2">
      <h3 className="text-sm font-semibold text-fg">{title}</h3>
      {children}
    </section>
  );
}

function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[7rem_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-sm">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-fg-muted">{k}</dt>
          <dd className="min-w-0 break-words text-fg">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Company ids to names, from the Companies list every screen shares. */
function useCompanyNames(): (id: string) => string {
  const companies = useQuery({ queryKey: ["companies", ""], queryFn: () => listCompanies() });
  const names = new Map((companies.data?.companies ?? []).map((c) => [c.id, c.name]));
  return (id) => names.get(id) ?? id;
}

export function AuditEventDetail({ eventId }: { eventId: string }) {
  const event = useQuery({ queryKey: ["audit-event", eventId], queryFn: () => getAuditEvent(eventId) });

  if (event.isPending) {
    return (
      <div aria-busy="true" aria-label="Loading the event">
        <SkeletonText lines={5} />
      </div>
    );
  }
  if (event.isError) {
    return (
      <ErrorState
        title="This event did not load"
        error={event.error}
        onRetry={() => void event.refetch()}
        retrying={event.isRefetching}
      />
    );
  }
  const e = event.data;
  const run = auditRunSummary(e.agent_run);

  return (
    <div className="flex flex-col gap-6">
      <Section title="Event">
        <p className="text-base text-fg">{e.summary}</p>
        <div>
          <Facts
            rows={[
              [
                "When",
                <span key="w">
                  <time dateTime={e.occurred_at}>{formatStamp(e.occurred_at)}</time>{" "}
                  <span className="text-fg-muted">({formatRelative(e.occurred_at)})</span>
                </span>,
              ],
              ["Who", actorLabel(e)],
              ["Path", pathLabel(e.path)],
              [
                "Action",
                <span key="a">
                  {actionLabel(e.action)} <span className="font-mono text-xs text-fg-muted">{e.action}</span>
                </span>,
              ],
              ["Entity", <Subject key="s" event={e} />],
              ...(e.source_table ? [["Recorded", `copied from ${e.source_table} history`] as [string, ReactNode]] : []),
              ...(e.request_id
                ? [
                    [
                      "Request",
                      <span key="r" className="inline-flex items-center gap-1">
                        <span className="font-mono text-xs text-fg-muted">{e.request_id}</span>
                        <CopyButton value={e.request_id} label="Copy request id" />
                      </span>,
                    ] as [string, ReactNode],
                  ]
                : []),
            ]}
          />
        </div>
      </Section>
      <Body event={e} run={run} />
    </div>
  );
}

/** The subject, linked to where it lives -- unless it is gone, when its
 *  stored label stands alone and says so. */
function Subject({ event }: { event: Detail }) {
  const s = event.subject;
  const label = s.label ?? storedSubjectLabel(event);
  const href = s.exists ? subjectHref(event, s.attributes as Dict) : null;
  return (
    <span>
      <span className="text-fg-muted">{subjectTypeLabel(s.type)}: </span>
      {href ? (
        <Link href={href} className={LINK}>
          {label}
        </Link>
      ) : (
        <span>{label}</span>
      )}
      {!s.exists ? <span className="text-fg-muted"> (no longer exists)</span> : null}
    </span>
  );
}

function Body({ event, run }: { event: Detail; run: AuditRunSummary | null }) {
  if (run) return <ResearchRun event={event} run={run} />;
  if (event.subject_type === "extraction_run") return <ExtractionRun event={event} />;
  if (event.action === "extracted_value.reviewed") return <ValueReview event={event} />;
  if (event.action === "schema.published") return <SchemaPublish event={event} />;
  if (event.subject_type === "report") return <FilingChange event={event} />;
  return <Details details={event.details as Dict} />;
}

// ------------------------------------------------------------------- diffs

type DiffKind = "added" | "removed" | "changed" | "same";

const DIFF: Record<DiffKind, { sign: string; word: string; className: string }> = {
  added: { sign: "+", word: "added", className: "bg-positive-subtle text-positive" },
  removed: { sign: "−", word: "removed", className: "bg-negative-subtle text-negative" },
  changed: { sign: "~", word: "changed", className: "bg-warning-subtle text-warning" },
  same: { sign: "=", word: "unchanged", className: "bg-surface-2 text-fg-muted" },
};

/** The sign that says what happened to a line, in its tone. */
function Sign({ kind }: { kind: DiffKind }) {
  const d = DIFF[kind];
  return (
    <span aria-hidden="true" className={cn("inline-flex size-5 shrink-0 items-center justify-center rounded-sm font-mono text-xs font-semibold", d.className)}>
      {d.sign}
    </span>
  );
}

/** One side of a before/after pair: the value, signed and toned. */
function Side({ kind, value }: { kind: "added" | "removed" | "same"; value: string }) {
  if (value === "—") return <span className="text-fg-subtle">—</span>;
  if (kind === "same") return <span className="break-words text-fg">{value}</span>;
  const d = DIFF[kind];
  return (
    <span className={cn("inline-flex max-w-full items-baseline gap-1.5 rounded-sm px-1.5 py-0.5", d.className)}>
      <span aria-hidden="true" className="font-mono text-xs font-semibold">
        {d.sign}
      </span>
      <span className={cn("min-w-0 break-words text-fg", kind === "removed" && "line-through decoration-negative")}>{value}</span>
    </span>
  );
}

// ---------------------------------------------------------------- research

const DECISION_TONE: Record<string, PillTone> = { approved: "positive", rejected: "negative", pending: "warning" };

function ResearchRun({ event, run }: { event: Detail; run: AuditRunSummary }) {
  const name = useCompanyNames();
  const d = event.details as Dict;
  const question = str(d.question) ?? run.request;
  const scope = Array.isArray(d.company_ids) ? (d.company_ids as unknown[]).filter((x): x is string => typeof x === "string") : null;

  if (!run.exists) {
    return (
      <Section title="Agent run">
        {question ? <p className="text-sm text-fg">{question}</p> : null}
        <p className={MUTED}>This Agent run no longer exists.</p>
      </Section>
    );
  }
  const tokens = (run.input_tokens ?? 0) + (run.output_tokens ?? 0);
  const fallback = (
    <Facts
      rows={[
        ["Status", show(run.status?.replace(/_/g, " "))],
        ["Duration", duration(run.created_at, run.finished_at)],
        ["Tokens", <span key="t" className="tabular">{tokens.toLocaleString("en-IN")}</span>],
        ["Tool calls", show(run.tool_calls)],
      ]}
    />
  );
  return (
    <>
      <Section title="Question">
        <p className="text-sm text-fg">{question ?? "—"}</p>
        {scope ? (
          <p className="text-xs text-fg-muted">
            Scope: {scope.length ? scope.map(name).join(", ") : "every Report FDI holds"}
          </p>
        ) : null}
      </Section>
      <Section title="Approvals">
        {run.approvals.length === 0 ? (
          <p className={MUTED}>The run asked for none.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {run.approvals.map((a) => (
              <li key={a.approval_id} className="rounded-lg border border-line bg-surface-1 p-3 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusPill tone={DECISION_TONE[a.status] ?? "neutral"}>
                    {a.status.charAt(0).toUpperCase() + a.status.slice(1)}
                  </StatusPill>
                  <span className="font-medium text-fg">{a.action.replace(/_/g, " ")}</span>
                </div>
                <p className="mt-1 break-words font-mono text-xs text-fg-muted">{a.arguments_summary}</p>
                <p className="mt-1 text-xs text-fg">
                  {a.decided_at ? `${a.decided_by_email ?? "Someone"} · ${formatStamp(a.decided_at)}` : "Not answered"}
                </p>
                {a.note ? (
                  <p className="mt-1 text-xs text-fg">
                    <span className="text-fg-muted">Note: </span>
                    <q>{a.note}</q>
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </Section>
      <Section title="Agent run">
        <RunDetail runId={run.id} showQuestion={false} fallback={fallback} />
      </Section>
    </>
  );
}

// -------------------------------------------------------------- extraction

function ExtractionRun({ event }: { event: Detail }) {
  const d = event.details as Dict;
  const a = event.subject.attributes as Dict;
  const schemaId = str(d.schema_id) ?? str(a.schema_id);
  const version = num(a.schema_version) ?? num(d.version);
  const draft = d.use_draft === true || a.is_draft === true;
  const reports = Array.isArray(d.report_ids) ? (d.report_ids as unknown[]).filter((x): x is string => typeof x === "string") : [];
  const fields = Array.isArray(d.field_ids) ? d.field_ids.length : null;
  const counts = a.counts && typeof a.counts === "object" ? (a.counts as Dict) : null;
  return (
    <>
      <Section title="Extraction run">
        <Facts
          rows={[
            [
              "Schema",
              schemaId ? (
                <Link key="s" href={`/schemas/${encodeURIComponent(schemaId)}?tab=extraction`} className={cn(LINK, "font-mono text-xs")}>
                  {schemaId.slice(0, 8)}
                </Link>
              ) : (
                "—"
              ),
            ],
            ["Version", draft ? "the draft (dry run)" : version !== null ? `v${version}` : "latest"],
            ["Fields", fields !== null ? String(fields) : "every Field"],
            ["Status", show(str(a.status)?.replace(/_/g, " "))],
            ...(str(d.retry_of) ? [["Retry of", <span key="r" className="font-mono text-xs">{show(d.retry_of)}</span>] as [string, ReactNode]] : []),
          ]}
        />
      </Section>
      <Section title={`Filings (${reports.length})`}>
        {reports.length ? (
          <ul className="flex flex-col gap-1 text-sm">
            {reports.map((id) => (
              <li key={id}>
                <Link href={`/documents/${encodeURIComponent(id)}`} className={cn(LINK, "font-mono text-xs")}>
                  {id}
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <p className={MUTED}>None recorded.</p>
        )}
      </Section>
      <Section title="Counts">
        {counts && Object.keys(counts).length ? (
          <Facts
            rows={Object.entries(counts).map(([k, v]) => [detailKeyLabel(k), <span key={k} className="tabular">{show(v)}</span>])}
          />
        ) : (
          <p className={MUTED}>{event.subject.exists ? "Not counted yet." : "The run no longer exists."}</p>
        )}
      </Section>
    </>
  );
}

function ValueReview({ event }: { event: Detail }) {
  const d = event.details as Dict;
  const a = event.subject.attributes as Dict;
  return (
    <Section title="Review">
      <Facts
        rows={[
          ["Decision", show(d.review)],
          ["Value given", show(d.value)],
          ["Note", show(d.note)],
          ["Value now", show(a.value)],
        ]}
      />
    </Section>
  );
}

// ------------------------------------------------------------------ schema

function SchemaPublish({ event }: { event: Detail }) {
  const d = event.details as Dict;
  const version = num(d.version);
  const previous = version !== null && version > 1 ? version - 1 : null;
  const diff = useQuery({
    queryKey: ["schema-diff", event.subject_id, version, previous],
    queryFn: () => getSchemaVersionDiff(event.subject_id, version as number, previous as number),
    enabled: previous !== null && event.subject.exists,
  });
  const total = diff.data ? diff.data.added.length + diff.data.removed.length + diff.data.changed.length : 0;
  return (
    <>
      <Section title="Published">
        <Facts
          rows={[
            ["Version", version !== null ? `v${version}` : "—"],
            ["Fields", show(d.field_count)],
            ["Notes", show(d.notes)],
          ]}
        />
      </Section>
      <Section title={previous !== null ? `Changes from v${previous}` : "Changes"}>
        {previous === null ? (
          <p className={MUTED}>The first version: every Field is new.</p>
        ) : !event.subject.exists ? (
          <p className={MUTED}>The schema no longer exists.</p>
        ) : diff.isPending ? (
          <SkeletonText lines={3} />
        ) : diff.isError ? (
          <ErrorState compact title="The diff did not load" error={diff.error} onRetry={() => void diff.refetch()} />
        ) : total === 0 ? (
          <p className={MUTED}>No Field changed.</p>
        ) : (
          <>
            <p className="tabular text-xs text-fg-muted">
              {diff.data.added.length} added, {diff.data.removed.length} removed, {diff.data.changed.length} changed
            </p>
            <ul aria-label="Field changes" className="overflow-hidden rounded-lg border border-line bg-surface-1 text-sm">
              {diff.data.removed.map((f) => (
                <DiffLine key={`r${f.field_id}`} kind="removed" name={f.name} />
              ))}
              {diff.data.added.map((f) => (
                <DiffLine key={`a${f.field_id}`} kind="added" name={f.name} />
              ))}
              {diff.data.changed.map((f) => (
                <DiffLine key={`c${f.field_id}`} kind="changed" name={f.name} note={`changed: ${f.changed.map((c) => c.replace(/_/g, " ")).join(", ")}`} />
              ))}
            </ul>
          </>
        )}
      </Section>
    </>
  );
}

function DiffLine({ kind, name, note }: { kind: "added" | "removed" | "changed"; name: string; note?: string }) {
  return (
    <li className="flex items-center gap-2 border-b border-line px-3 py-2 last:border-b-0">
      <Sign kind={kind} />
      <span className={cn("min-w-0 flex-1 break-words text-fg", kind === "removed" && "line-through decoration-negative")}>{name}</span>
      <span className="shrink-0 text-xs text-fg-muted">{note ?? DIFF[kind].word}</span>
    </li>
  );
}

// ----------------------------------------------------------------- filings

function FilingChange({ event }: { event: Detail }) {
  const name = useCompanyNames();
  const changes = filingChanges(event);
  const render = (key: string, value: unknown) =>
    key === "company_id" && typeof value === "string" ? name(value) : show(value);
  const head = "border-b border-line px-3 py-2 text-left text-xs font-medium text-fg-muted";
  const cell = "border-b border-line px-3 py-2 align-top group-last/change:border-b-0";
  return (
    <Section title="Before and after">
      {changes.length === 0 ? (
        <p className={MUTED}>Nothing else was recorded.</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-line bg-surface-1">
          <table className="w-full border-separate border-spacing-0 text-sm">
            <caption className="sr-only">Before and after</caption>
            <thead>
              <tr>
                <th scope="col" className={head}>What</th>
                <th scope="col" className={head}>Before</th>
                <th scope="col" className={head}>After</th>
              </tr>
            </thead>
            <tbody>
              {changes.map((c) => {
                const kind = changeKind(c);
                return (
                  <tr key={c.key} className="group/change">
                    <th scope="row" className={cn(cell, "whitespace-nowrap text-left font-normal text-fg-muted")}>
                      {detailKeyLabel(c.key)}
                    </th>
                    <td className={cell}>
                      <Side kind={kind === "same" ? "same" : "removed"} value={render(c.key, c.before)} />
                    </td>
                    <td className={cell}>
                      <span className="flex items-baseline gap-2">
                        {kind === "changed" ? <ArrowRight aria-hidden="true" className="size-3 shrink-0 self-center text-fg-subtle" /> : null}
                        <Side kind={kind === "same" ? "same" : "added"} value={render(c.key, c.after)} />
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

// ----------------------------------------------------------------- generic

/** Any other event: what it recorded, field by field, as written. The API
 *  carries no before/after for these, so none is drawn; a nested record
 *  reads as its own short list. */
function Details({ details }: { details: Dict }) {
  const rows = Object.entries(details ?? {}).filter(([k]) => !k.startsWith("_"));
  if (!rows.length) return null;
  return (
    <Section title="Details">
      <Facts rows={rows.map(([k, v]) => [detailKeyLabel(k), <DetailValue key={k} value={v} />])} />
    </Section>
  );
}

function DetailValue({ value }: { value: unknown }) {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const entries = Object.entries(value as Dict);
    if (!entries.length) return <>—</>;
    return (
      <ul className="flex flex-col gap-0.5">
        {entries.map(([k, v]) => (
          <li key={k}>
            <span className="text-fg-muted">{detailKeyLabel(k)}: </span>
            {show(v)}
          </li>
        ))}
      </ul>
    );
  }
  return <>{show(value)}</>;
}
