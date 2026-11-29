"use client";

/** One Audit event in the Audit log's drawer (UX8, #89): who did what and
 *  when, its subject as it is now (a gone subject keeps its stored label and
 *  loses its link), and what the event is about in full:
 *
 *  - a research question or Approval: the Agent run -- question, scope,
 *    Approvals (who, when, decision), and the run itself through RunDetail
 *    (plan, tasks, tool calls, answer and citations, duration and spend);
 *  - an Extraction run: its schema and version, filings and counts;
 *  - an Extracted value review: the decision, value and note;
 *  - a schema publish: the diff to the previous version;
 *  - a filing upload, deletion or link change: before and after. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import type { ReactNode } from "react";

import {
  actionLabel,
  actorLabel,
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
import { duration } from "@/lib/format";
import { RunDetail } from "@/components/activity/RunDetail";
import { Button } from "@/components/ui/Button";
import { SkeletonText } from "@/components/ui/Skeleton";
import { StatusMark } from "@/components/ui/StatusMark";

type Dict = Record<string, unknown>;

const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** A detail value as text: lists joined, objects as compact JSON. */
function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) return value.length ? value.map(show).join(", ") : "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} style={{ display: "grid", gap: "var(--sp-2)" }}>
      <h3 className="eyebrow">{title}</h3>
      {children}
    </section>
  );
}

function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl style={{ display: "grid", gridTemplateColumns: "max-content minmax(0, 1fr)", gap: "var(--sp-1) var(--sp-4)", fontSize: "var(--text-sm)" }}>
      {rows.map(([k, v]) => (
        <div key={k} style={{ display: "contents" }}>
          <dt style={{ color: "var(--ink-soft)" }}>{k}</dt>
          <dd style={{ minWidth: 0, overflowWrap: "anywhere" }}>{v}</dd>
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
      <div role="alert" style={{ display: "grid", gap: "var(--sp-2)", fontSize: "var(--text-sm)" }}>
        <p>{(event.error as Error).message}</p>
        <div>
          <Button size="sm" onClick={() => void event.refetch()}>Try again</Button>
        </div>
      </div>
    );
  }
  const e = event.data;
  const run = auditRunSummary(e.agent_run);

  return (
    <div style={{ display: "grid", gap: "var(--sp-6)" }}>
      <Section title="Event">
        <p style={{ fontSize: "var(--text-sm)" }}>{e.summary}</p>
        <Facts
          rows={[
            ["When", formatStamp(e.occurred_at)],
            ["Who", actorLabel(e)],
            ["Path", pathLabel(e.path)],
            ["Action", <span key="a">{actionLabel(e.action)} <span className="data" style={{ color: "var(--ink-soft)" }}>{e.action}</span></span>],
            ["Subject", <Subject key="s" event={e} />],
            ...(e.source_table ? [["Recorded", `copied from ${e.source_table} history`] as [string, ReactNode]] : []),
          ]}
        />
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
      <span style={{ color: "var(--ink-soft)" }}>{subjectTypeLabel(s.type)}: </span>
      {href ? <Link href={href}>{label}</Link> : <span>{label}</span>}
      {!s.exists ? <span style={{ color: "var(--ink-soft)" }}> (no longer exists)</span> : null}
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

// ---------------------------------------------------------------- research

const DECISION_STATE = { approved: "verified", rejected: "failed", pending: "awaiting" } as const;

function ResearchRun({ event, run }: { event: Detail; run: AuditRunSummary }) {
  const name = useCompanyNames();
  const d = event.details as Dict;
  const question = str(d.question) ?? run.request;
  const scope = Array.isArray(d.company_ids) ? (d.company_ids as unknown[]).filter((x): x is string => typeof x === "string") : null;

  if (!run.exists) {
    return (
      <Section title="Agent run">
        {question ? <p style={{ fontSize: "var(--text-sm)" }}>{question}</p> : null}
        <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>This Agent run no longer exists.</p>
      </Section>
    );
  }
  const tokens = (run.input_tokens ?? 0) + (run.output_tokens ?? 0);
  const fallback = (
    <Facts
      rows={[
        ["Status", show(run.status?.replace(/_/g, " "))],
        ["Duration", duration(run.created_at, run.finished_at)],
        ["Tokens", tokens.toLocaleString("en-IN")],
        ["Tool calls", show(run.tool_calls)],
      ]}
    />
  );
  return (
    <>
      <Section title="Question">
        <p style={{ fontSize: "var(--text-sm)" }}>{question ?? "—"}</p>
        {scope ? (
          <p style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
            Scope: {scope.length ? scope.map(name).join(", ") : "every Report FDI holds"}
          </p>
        ) : null}
      </Section>
      <Section title="Approvals">
        {run.approvals.length === 0 ? (
          <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>The run asked for none.</p>
        ) : (
          <ul style={{ display: "grid", gap: "var(--sp-3)" }}>
            {run.approvals.map((a) => (
              <li key={a.approval_id} style={{ fontSize: "var(--text-sm)" }}>
                <div className="flex" style={{ gap: "var(--sp-2)", alignItems: "baseline", flexWrap: "wrap" }}>
                  <StatusMark
                    state={DECISION_STATE[a.status as keyof typeof DECISION_STATE] ?? "neutral"}
                    label={a.status.charAt(0).toUpperCase() + a.status.slice(1)}
                  />
                  <span>{a.action.replace(/_/g, " ")}</span>
                </div>
                <p style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", marginTop: 2 }}>
                  {a.arguments_summary}
                </p>
                <p style={{ fontSize: "var(--text-xs)", marginTop: 2 }}>
                  {a.decided_at
                    ? `${a.decided_by_email ?? "Someone"} · ${formatStamp(a.decided_at)}`
                    : "Not answered"}
                </p>
                {a.note ? (
                  <p style={{ fontSize: "var(--text-xs)", marginTop: 2 }}>
                    <span style={{ color: "var(--ink-soft)" }}>Note: </span>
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
            ["Schema", schemaId ? <Link key="s" href={`/schemas/${encodeURIComponent(schemaId)}?tab=extraction`}>{schemaId.slice(0, 8)}</Link> : "—"],
            ["Version", draft ? "the draft (dry run)" : version !== null ? `v${version}` : "latest"],
            ["Fields", fields !== null ? String(fields) : "every Field"],
            ["Status", show(str(a.status)?.replace(/_/g, " "))],
            ...(str(d.retry_of) ? [["Retry of", show(d.retry_of)] as [string, ReactNode]] : []),
          ]}
        />
      </Section>
      <Section title={`Filings (${reports.length})`}>
        {reports.length ? (
          <ul style={{ fontSize: "var(--text-sm)", display: "grid", gap: 2 }}>
            {reports.map((id) => (
              <li key={id}><Link href={`/documents/${encodeURIComponent(id)}`} className="data">{id}</Link></li>
            ))}
          </ul>
        ) : (
          <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>None recorded.</p>
        )}
      </Section>
      <Section title="Counts">
        {counts && Object.keys(counts).length ? (
          <Facts rows={Object.entries(counts).map(([k, v]) => [k.replace(/_/g, " "), show(v)])} />
        ) : (
          <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
            {event.subject.exists ? "Not counted yet." : "The run no longer exists."}
          </p>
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
          <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>The first version: every Field is new.</p>
        ) : !event.subject.exists ? (
          <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>The schema no longer exists.</p>
        ) : diff.isPending ? (
          <SkeletonText lines={3} />
        ) : diff.isError ? (
          <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{(diff.error as Error).message}</p>
        ) : diff.data.added.length + diff.data.removed.length + diff.data.changed.length === 0 ? (
          <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>No Field changed.</p>
        ) : (
          <ul aria-label="Field changes" style={{ fontSize: "var(--text-sm)", display: "grid", gap: 2 }}>
            {diff.data.added.map((f) => <li key={`a${f.field_id}`}><span className="data">+</span> {f.name} <span style={{ color: "var(--ink-soft)" }}>added</span></li>)}
            {diff.data.removed.map((f) => <li key={`r${f.field_id}`}><span className="data">−</span> <s>{f.name}</s> <span style={{ color: "var(--ink-soft)" }}>removed</span></li>)}
            {diff.data.changed.map((f) => <li key={`c${f.field_id}`}><span className="data">~</span> {f.name} <span style={{ color: "var(--ink-soft)" }}>changed: {f.changed.join(", ")}</span></li>)}
          </ul>
        )}
      </Section>
    </>
  );
}

// ----------------------------------------------------------------- filings

function FilingChange({ event }: { event: Detail }) {
  const name = useCompanyNames();
  const changes = filingChanges(event);
  const render = (key: string, value: unknown) =>
    key === "company_id" && typeof value === "string" ? name(value) : show(value);
  return (
    <Section title="Before and after">
      {changes.length === 0 ? (
        <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>Nothing else was recorded.</p>
      ) : (
        <div className="table-scroll">
          <table className="ledger-table">
            <caption className="sr-only">Before and after</caption>
            <thead>
              <tr><th scope="col">What</th><th scope="col">Before</th><th scope="col">After</th></tr>
            </thead>
            <tbody>
              {changes.map((c) => (
                <tr key={c.key}>
                  <th scope="row" style={{ fontWeight: "var(--weight-regular)" }}>{detailKeyLabel(c.key)}</th>
                  <td>{render(c.key, c.before)}</td>
                  <td>{render(c.key, c.after)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

// ----------------------------------------------------------------- generic

function Details({ details }: { details: Dict }) {
  const rows = Object.entries(details ?? {}).filter(([k]) => !k.startsWith("_"));
  if (!rows.length) return null;
  return (
    <Section title="Details">
      <Facts rows={rows.map(([k, v]) => [detailKeyLabel(k), show(v)])} />
    </Section>
  );
}
