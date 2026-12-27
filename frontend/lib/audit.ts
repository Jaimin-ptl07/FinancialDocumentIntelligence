/** The Audit log's pure rules (UX8, #89, ADR-0018): the filters as they live
 *  in the URL and as the API wants them, the day an event falls on, and how
 *  an event's action, actor and subject read to an analyst. No I/O here, so
 *  the screen and its tests agree on one set of rules. */

import type { AuditEvent } from "./api/schema";

// --------------------------------------------------------------------- paths

export type AuditPath = AuditEvent["path"];

/** The execution paths, in the order the filter offers them. */
export const PATHS: readonly { value: AuditPath; label: string }[] = [
  { value: "research", label: "Research" },
  { value: "extraction", label: "Extraction" },
  { value: "filings", label: "Filings" },
  { value: "schema", label: "Schema" },
  { value: "registry", label: "Prompts & models" },
];

const PATH_VALUES = new Set<string>(PATHS.map((p) => p.value));

export const pathLabel = (path: string) => PATHS.find((p) => p.value === path)?.label ?? path;

// ------------------------------------------------------------------- actions

/** Every action the backend records (`@audited(...)` across `/api/v1`),
 *  as an analyst reads it. An action not listed here still reads sensibly
 *  (see `actionLabel`). */
export const ACTION_LABELS: Readonly<Record<string, string>> = {
  "company.created": "Created a Company",
  "company.updated": "Updated a Company",
  "company.identifier_added": "Added a Company identifier",
  "company.identifier_removed": "Removed a Company identifier",
  "report.uploaded": "Uploaded a filing",
  "report.deleted": "Deleted a filing",
  "report.link_confirmed": "Confirmed a filing's Company",
  "report.link_corrected": "Corrected a filing's Company",
  "report.fiscal_year_corrected": "Corrected a filing's Fiscal year",
  "conversation.created": "Started a Conversation",
  "conversation.renamed": "Renamed a Conversation",
  "conversation.scope_changed": "Changed a Conversation's scope",
  "conversation.deleted": "Deleted a Conversation",
  "conversation.message_posted": "Asked a research question",
  "research_session.created": "Started a Research session",
  "research_session.updated": "Updated a Research session",
  "research_session.deleted": "Deleted a Research session",
  "research_session.message_posted": "Asked in a Research session",
  "research_report.created": "Requested a Research report",
  "agent_run.cancelled": "Cancelled an Agent run",
  "agent_run.resumed": "Resumed an Agent run",
  "approval.decided": "Answered an Approval",
  "workspace.created": "Created a Workspace",
  "workspace.renamed": "Renamed a Workspace",
  "workspace.deleted": "Deleted a Workspace",
  "workspace.company_added": "Added a Company to a Workspace",
  "workspace.company_removed": "Removed a Company from a Workspace",
  "schema.created": "Created a schema",
  "schema.forked": "Forked a schema",
  "schema.updated": "Updated a schema",
  "schema.draft_edited": "Edited a schema draft",
  "schema.published": "Published a schema version",
  "schema.draft_restored": "Restored a version into a schema draft",
  "schema.draft_discarded": "Discarded a schema draft",
  "extraction_run.started": "Started an Extraction run",
  "extraction_run.retried": "Retried an Extraction run",
  "extracted_value.reviewed": "Reviewed an Extracted value",
  "extracted_value.correction_requested": "Asked to correct an Extracted value",
  "llm_registry.draft_saved": "Saved a prompt or model draft",
  "llm_registry.code_draft": "Drafted a prompt changed in code",
  "llm_registry.draft_discarded": "Replaced a draft with a code change",
  "llm_registry.eval_started": "Started a registry eval",
  "llm_registry.eval_finished": "Finished a registry eval",
  "llm_registry.approved": "Approved a prompt or model version",
  "llm_registry.discarded": "Discarded a prompt or model draft",
  "llm_registry.rolled_back": "Rolled back a prompt or model version",
  "llm_registry.promoted": "Promoted a prompt or model version",
  "llm_registry.test_call": "Test-called a model deployment",
};

/** `company.identifier_added` -> "Company identifier added" when unknown. */
export function actionLabel(action: string): string {
  const known = ACTION_LABELS[action];
  if (known) return known;
  const words = action.replace(/[._]/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The action filter's options: each known action by its label. */
export const ACTION_OPTIONS = Object.entries(ACTION_LABELS)
  .map(([value, label]) => ({ value, label }))
  .sort((a, b) => a.label.localeCompare(b.label));

// ------------------------------------------------------------------- filters

/** The filters as they live in the URL (`/audit?path=research&q=...`), so a
 *  view can be shared. Dates are calendar days (`YYYY-MM-DD`), inclusive
 *  at both ends, in the viewer's own time zone. */
export interface AuditFilters {
  user?: string;
  path?: AuditPath;
  company?: string;
  action?: string;
  from?: string;
  to?: string;
  q?: string;
}

/** The order the keys are written in, so one view always has one URL. */
const FILTER_KEYS = ["user", "path", "company", "action", "from", "to", "q"] as const;

const DAY = /^\d{4}-\d{2}-\d{2}$/;

/** The filters out of a query string. Anything malformed is dropped rather
 *  than sent: a bad shared link shows everything, not an error. */
export function filtersFromSearch(params: URLSearchParams): AuditFilters {
  const read = (key: string) => {
    const value = params.get(key)?.trim();
    return value ? value : undefined;
  };
  const out: AuditFilters = {};
  const user = read("user");
  if (user) out.user = user;
  const path = read("path");
  if (path && PATH_VALUES.has(path)) out.path = path as AuditPath;
  const company = read("company");
  if (company) out.company = company;
  const action = read("action");
  if (action) out.action = action;
  const from = read("from");
  if (from && DAY.test(from)) out.from = from;
  const to = read("to");
  if (to && DAY.test(to)) out.to = to;
  const q = read("q");
  if (q) out.q = q;
  return out;
}

/** The query string for `filters` (plus any extra keys, e.g. the open
 *  event), without the leading `?`. Empty values are left out. */
export function searchFromFilters(
  filters: AuditFilters,
  extra: Record<string, string | null | undefined> = {},
): string {
  const search = new URLSearchParams();
  for (const key of FILTER_KEYS) {
    const value = filters[key];
    if (value) search.set(key, value);
  }
  for (const [key, value] of Object.entries(extra)) if (value) search.set(key, value);
  return search.toString();
}

export const hasFilters = (filters: AuditFilters) => FILTER_KEYS.some((k) => Boolean(filters[k]));

/** How many filters are set, for the "Clear filters" count. */
export const filterCount = (filters: AuditFilters) => FILTER_KEYS.filter((k) => Boolean(filters[k])).length;

/** Local midnight of a `YYYY-MM-DD` day, plus `addDays`, as an ISO instant
 *  with its zone (the API refuses a naive time). */
function startOfDay(day: string, addDays = 0): string {
  const [y, m, d] = day.split("-").map(Number);
  return new Date(y, m - 1, d + addDays).toISOString();
}

/** The API's query parameters for `filters`: `from` is the start of its
 *  day, `to` the start of the day after (the API's `to` is exclusive). */
export function apiParams(filters: AuditFilters): Record<string, string> {
  const out: Record<string, string> = {};
  if (filters.user) out.user_id = filters.user;
  if (filters.path) out.path = filters.path;
  if (filters.company) out.company_id = filters.company;
  if (filters.action) out.action = filters.action;
  if (filters.from) out.from = startOfDay(filters.from);
  if (filters.to) out.to = startOfDay(filters.to, 1);
  if (filters.q) out.q = filters.q;
  return out;
}

// ---------------------------------------------------------------- day groups

const pad = (n: number) => String(n).padStart(2, "0");

/** The viewer's calendar day an instant falls on, `YYYY-MM-DD`. */
export function localDay(at: string | Date): string {
  const d = typeof at === "string" ? new Date(at) : at;
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

const DAY_FORMAT = new Intl.DateTimeFormat("en-IN", {
  weekday: "short",
  day: "numeric",
  month: "short",
  year: "numeric",
});

/** "Today", "Yesterday", else "Fri, 27 Nov 2026". */
export function dayLabel(day: string, now: Date = new Date()): string {
  if (day === localDay(now)) return "Today";
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (day === localDay(yesterday)) return "Yesterday";
  const [y, m, d] = day.split("-").map(Number);
  return DAY_FORMAT.format(new Date(y, m - 1, d));
}

export interface DayGroup<T> {
  day: string;
  label: string;
  events: T[];
}

/** Events (newest first, as the API pages them) grouped by the viewer's
 *  calendar day, keeping their order. Pages appended later extend the last
 *  day rather than starting a second group for it. */
export function groupByDay<T extends { occurred_at: string }>(
  events: readonly T[],
  now: Date = new Date(),
): DayGroup<T>[] {
  const groups: DayGroup<T>[] = [];
  for (const event of events) {
    const day = localDay(event.occurred_at);
    const last = groups[groups.length - 1];
    if (last?.day === day) last.events.push(event);
    else groups.push({ day, label: dayLabel(day, now), events: [event] });
  }
  return groups;
}

const TIME_FORMAT = new Intl.DateTimeFormat("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false });
const STAMP_FORMAT = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "medium" });

export const formatTime = (at: string) => TIME_FORMAT.format(new Date(at));
export const formatStamp = (at: string) => STAMP_FORMAT.format(new Date(at));

// --------------------------------------------------------------------- actor

type ActorFields = Pick<AuditEvent, "actor_kind" | "user_email" | "user_id">;

/** Who acted: the Invitee, or the agent / system on an Invitee's behalf. */
export function actorLabel(event: ActorFields): string {
  const who = event.user_email ?? (event.user_id ? `user ${event.user_id.slice(0, 8)}` : null);
  if (event.actor_kind === "agent") return who ? `Agent for ${who}` : "Agent";
  if (event.actor_kind === "system") return who ? `System for ${who}` : "System";
  return who ?? "Unknown user";
}

// ------------------------------------------------------------------- subject

export const SUBJECT_TYPE_LABELS: Readonly<Record<string, string>> = {
  company: "Company",
  report: "Filing",
  workspace: "Workspace",
  conversation: "Conversation",
  research_session: "Research session",
  research_report: "Research report",
  agent_run: "Agent run",
  agent_approval: "Approval",
  extraction_schema: "Schema",
  extraction_run: "Extraction run",
  extracted_value: "Extracted value",
};

export const subjectTypeLabel = (type: string) => {
  const known = SUBJECT_TYPE_LABELS[type];
  if (known) return known;
  const words = type.replace(/_/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
};

const str = (value: unknown): string | null =>
  typeof value === "string" && value.trim() ? value : null;

/** What the event itself remembers of its subject's name -- the label the
 *  table shows, and the drawer's fallback once the subject is gone. */
export function storedSubjectLabel(event: Pick<AuditEvent, "subject_type" | "subject_id" | "details">): string {
  const d = (event.details ?? {}) as Record<string, unknown>;
  const name =
    str(d.name) ?? str(d.title) ?? str(d.filename) ?? str(d.auto_title) ?? str(d.doc_key) ?? str(d.question);
  if (name) return name.length > 80 ? `${name.slice(0, 79)}…` : name;
  return `${subjectTypeLabel(event.subject_type)} ${event.subject_id.slice(0, 8)}`;
}

/** Actions after which the subject no longer exists: the table must not
 *  link to it (the drawer checks every subject against the API). */
const GONE = /\.deleted$/;

type LinkFields = Pick<AuditEvent, "action" | "subject_type" | "subject_id" | "company_id" | "details">;

/** Where an event's subject lives in the app, or null when there is no
 *  screen for it (or it is gone). `attributes` are the subject as it is now
 *  (from `GET /audit-events/{id}`), which can place it more precisely. */
export function subjectHref(
  event: LinkFields,
  attributes: Record<string, unknown> = {},
): string | null {
  if (GONE.test(event.action)) return null;
  const id = encodeURIComponent(event.subject_id);
  const d = (event.details ?? {}) as Record<string, unknown>;
  const companyId = str(attributes.company_id) ?? event.company_id;
  switch (event.subject_type) {
    case "company":
      return `/companies/${id}`;
    case "report":
      // A Report not yet filed under a Company opens on its own (ADR-0017).
      return companyId ? `/companies/${encodeURIComponent(companyId)}/reports/${id}` : `/documents/${id}`;
    case "conversation":
      return `/research/${id}`;
    case "research_session":
      return `/research/sessions/${id}`;
    case "research_report": {
      const session = str(attributes.research_session_id) ?? str(d.research_session_id);
      return session ? `/research/sessions/${encodeURIComponent(session)}` : null;
    }
    case "extraction_schema":
      return `/schemas/${id}`;
    case "extraction_run": {
      // The schema it ran, on its Extraction tab where runs live (#87).
      const schema = str(attributes.schema_id) ?? str(d.schema_id);
      return schema ? `/schemas/${encodeURIComponent(schema)}?tab=extraction` : null;
    }
    case "extracted_value":
      // The old Company Extraction page redirects to the schema's tab (#87).
      return companyId ? `/companies/${encodeURIComponent(companyId)}/extraction` : null;
    case "agent_run":
      return `/audit?run=${id}`;
    default:
      return null;
  }
}

/** The Agent run an event is about, if any: the run as its subject, or the
 *  run its details name (a question posted, an Approval answered). */
export function linkedRunId(event: Pick<AuditEvent, "subject_type" | "subject_id" | "details">): string | null {
  if (event.subject_type === "agent_run") return event.subject_id;
  return str(((event.details ?? {}) as Record<string, unknown>).agent_run_id);
}

/** Of the events about one run, the one a deep link (`/audit?run=`) opens:
 *  the question that started it if it is there, else the oldest. */
const STARTS_A_RUN = new Set([
  "conversation.message_posted",
  "research_session.message_posted",
  "research_report.created",
]);

export function eventForRun<T extends Pick<AuditEvent, "action">>(events: readonly T[]): T | null {
  return events.find((e) => STARTS_A_RUN.has(e.action)) ?? events[events.length - 1] ?? null;
}

// ------------------------------------------------------------ before / after

export interface Change {
  key: string;
  before: unknown;
  after: unknown;
}

const KEY_LABELS: Readonly<Record<string, string>> = {
  company_id: "Company",
  fiscal_year: "Fiscal year",
  filename: "File",
  doc_key: "Filing key",
  version: "Version",
  byte_size: "Size (bytes)",
  checksum: "Checksum",
};

export const detailKeyLabel = (key: string) => {
  const known = KEY_LABELS[key];
  if (known) return known;
  const words = key.replace(/_/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
};

/** How one before/after pair reads in the diff: a value that appeared, one
 *  that went away, one replaced by another, or one left as it was (a
 *  confirmation names the value it confirms). */
export type ChangeKind = "added" | "removed" | "changed" | "same";

const blank = (value: unknown) => value === null || value === undefined || value === "";

export function changeKind(change: Pick<Change, "before" | "after">): ChangeKind {
  if (blank(change.before) && !blank(change.after)) return "added";
  if (!blank(change.before) && blank(change.after)) return "removed";
  if (blank(change.before) && blank(change.after)) return "same";
  return JSON.stringify(change.before) === JSON.stringify(change.after) ? "same" : "changed";
}

/** A filing event's before and after, from its details. A `[before, after]`
 *  pair is a change; an upload has nothing before; a deletion nothing
 *  after; a confirmation confirms the value it names. */
export function filingChanges(event: Pick<AuditEvent, "action" | "details">): Change[] {
  const d = (event.details ?? {}) as Record<string, unknown>;
  const out: Change[] = [];
  for (const [key, value] of Object.entries(d)) {
    if (key.startsWith("_")) continue;
    if (Array.isArray(value) && value.length === 2) out.push({ key, before: value[0], after: value[1] });
    else if (event.action === "report.uploaded") out.push({ key, before: null, after: value });
    else if (event.action === "report.deleted") out.push({ key, before: value, after: null });
    else out.push({ key, before: value, after: value });
  }
  return out;
}
