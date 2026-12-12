import { describe, expect, it } from "vitest";

import {
  actionLabel,
  actorLabel,
  apiParams,
  dayLabel,
  eventForRun,
  changeKind,
  detailKeyLabel,
  filingChanges,
  filterCount,
  filtersFromSearch,
  groupByDay,
  linkedRunId,
  localDay,
  pathLabel,
  searchFromFilters,
  storedSubjectLabel,
  subjectHref,
} from "./audit";

/** An instant at local wall-clock time, so day grouping is tested in the
 *  viewer's zone whatever zone the test runs in. */
const at = (y: number, m: number, d: number, h = 12, min = 0) => new Date(y, m - 1, d, h, min).toISOString();

describe("filters in the URL", () => {
  it("round-trips every filter, in one canonical order", () => {
    const filters = {
      q: "PAT",
      to: "2026-11-30",
      from: "2026-11-01",
      action: "report.uploaded",
      company: "c1",
      path: "filings" as const,
      user: "u1",
    };
    const search = searchFromFilters(filters);
    expect(search).toBe("user=u1&path=filings&company=c1&action=report.uploaded&from=2026-11-01&to=2026-11-30&q=PAT");
    expect(filtersFromSearch(new URLSearchParams(search))).toEqual(filters);
  });

  it("keeps the open event beside the filters and drops empty values", () => {
    expect(searchFromFilters({ path: "research", q: "" }, { event: "e1", run: null })).toBe("path=research&event=e1");
    expect(searchFromFilters({})).toBe("");
  });

  it("drops what a bad shared link got wrong instead of failing", () => {
    expect(filtersFromSearch(new URLSearchParams("path=nope&from=yesterday&to=2026-13&q=%20%20&company=c2"))).toEqual({
      company: "c2",
    });
  });

  it("offers the registry path (admin events about prompts and models)", () => {
    expect(filtersFromSearch(new URLSearchParams("path=registry"))).toEqual({ path: "registry" });
    expect(pathLabel("registry")).toBe("Prompts & models");
    expect(actionLabel("llm_registry.approved")).toBe("Approved a prompt or model version");
    expect(actionLabel("llm_registry.test_call")).toBe("Test-called a model deployment");
  });

  it("asks the API for whole local days: `to` is the start of the next day", () => {
    const params = apiParams({ from: "2026-11-01", to: "2026-11-30", user: "u1", company: "c1", q: "x", path: "schema", action: "schema" });
    expect(params).toEqual({
      user_id: "u1",
      company_id: "c1",
      path: "schema",
      action: "schema",
      q: "x",
      from: new Date(2026, 10, 1).toISOString(),
      to: new Date(2026, 11, 1).toISOString(),
    });
    expect(apiParams({})).toEqual({});
  });
});

describe("day groups", () => {
  const now = new Date(2026, 10, 29, 15, 0);

  it("groups newest-first events by the viewer's day, keeping their order", () => {
    const events = [
      { id: "a", occurred_at: at(2026, 11, 29, 14) },
      { id: "b", occurred_at: at(2026, 11, 29, 0, 5) },
      { id: "c", occurred_at: at(2026, 11, 28, 23, 55) },
      { id: "d", occurred_at: at(2026, 11, 20, 9) },
    ];
    const groups = groupByDay(events, now);
    expect(groups.map((g) => [g.label, g.events.map((e) => e.id)])).toEqual([
      ["Today", ["a", "b"]],
      ["Yesterday", ["c"]],
      [dayLabel("2026-11-20", now), ["d"]],
    ]);
    expect(groups[2].day).toBe("2026-11-20");
    expect(groups[2].label).toMatch(/20 Nov/);
  });

  it("extends the last day when the next page starts on it", () => {
    const first = [{ id: "a", occurred_at: at(2026, 11, 20, 10) }];
    const next = [{ id: "b", occurred_at: at(2026, 11, 20, 9) }];
    expect(groupByDay([...first, ...next], now)).toHaveLength(1);
  });

  it("reads days in local time", () => {
    expect(localDay(new Date(2026, 0, 5, 23, 59))).toBe("2026-01-05");
  });
});

describe("how an event reads", () => {
  it("labels known actions and humanises unknown ones", () => {
    expect(actionLabel("schema.published")).toBe("Published a schema version");
    expect(actionLabel("widget.spun_up")).toBe("Widget spun up");
  });

  it("names the actor, or the agent or system acting for one", () => {
    expect(actorLabel({ actor_kind: "user", user_email: "a@x.in", user_id: "u1" })).toBe("a@x.in");
    expect(actorLabel({ actor_kind: "agent", user_email: "a@x.in", user_id: "u1" })).toBe("Agent for a@x.in");
    expect(actorLabel({ actor_kind: "system", user_email: null, user_id: null })).toBe("System");
  });

  it("labels the subject from what the event stored", () => {
    expect(storedSubjectLabel({ subject_type: "report", subject_id: "d1", details: { filename: "ar.pdf" } })).toBe("ar.pdf");
    expect(storedSubjectLabel({ subject_type: "extraction_run", subject_id: "0123456789", details: {} })).toBe("Extraction run 01234567");
  });

  it("links each subject to its screen, and never a deleted one", () => {
    const base = { action: "x.y", subject_id: "s1", company_id: null, details: {} };
    expect(subjectHref({ ...base, subject_type: "company" })).toBe("/companies/s1");
    expect(subjectHref({ ...base, subject_type: "report", company_id: "c1" })).toBe("/companies/c1/reports/s1");
    expect(subjectHref({ ...base, subject_type: "report" })).toBe("/documents/s1");
    expect(subjectHref({ ...base, subject_type: "conversation" })).toBe("/research/s1");
    expect(subjectHref({ ...base, subject_type: "research_session" })).toBe("/research/sessions/s1");
    expect(subjectHref({ ...base, subject_type: "extraction_schema" })).toBe("/schemas/s1");
    expect(subjectHref({ ...base, subject_type: "extraction_run", details: { schema_id: "sc1" } })).toBe("/schemas/sc1?tab=extraction");
    expect(subjectHref({ ...base, subject_type: "agent_approval" })).toBeNull();
    expect(subjectHref({ ...base, action: "report.deleted", subject_type: "report", company_id: "c1" })).toBeNull();
    expect(subjectHref({ ...base, subject_type: "report" }, { company_id: "c9" })).toBe("/companies/c9/reports/s1");
  });

  it("finds the run an event is about, and the event a run link opens", () => {
    expect(linkedRunId({ subject_type: "agent_run", subject_id: "r1", details: {} })).toBe("r1");
    expect(linkedRunId({ subject_type: "conversation", subject_id: "c1", details: { agent_run_id: "r2" } })).toBe("r2");
    expect(linkedRunId({ subject_type: "company", subject_id: "c1", details: {} })).toBeNull();
    // Newest first: the cancellation, the Approval, then the question.
    const events = [{ action: "agent_run.cancelled" }, { action: "approval.decided" }, { action: "conversation.message_posted" }];
    expect(eventForRun(events)).toBe(events[2]);
    expect(eventForRun(events.slice(0, 2))).toBe(events[1]);
    expect(eventForRun([])).toBeNull();
  });
});

describe("a filing's before and after", () => {
  it("reads a [before, after] pair as a change", () => {
    expect(filingChanges({ action: "report.fiscal_year_corrected", details: { fiscal_year: ["FY2024-25", "FY2025-26"] } })).toEqual([
      { key: "fiscal_year", before: "FY2024-25", after: "FY2025-26" },
    ]);
  });

  it("has nothing before an upload and nothing after a deletion", () => {
    expect(filingChanges({ action: "report.uploaded", details: { filename: "a.pdf" } })).toEqual([
      { key: "filename", before: null, after: "a.pdf" },
    ]);
    expect(filingChanges({ action: "report.deleted", details: { filename: "a.pdf", _truncated: ["x"] } })).toEqual([
      { key: "filename", before: "a.pdf", after: null },
    ]);
  });
});

describe("how a before/after pair reads in the diff", () => {
  it("tells added, removed, changed and unchanged apart", () => {
    expect(changeKind({ before: null, after: "a.pdf" })).toBe("added");
    expect(changeKind({ before: "a.pdf", after: null })).toBe("removed");
    expect(changeKind({ before: "FY2024-25", after: "FY2025-26" })).toBe("changed");
    expect(changeKind({ before: "c1", after: "c1" })).toBe("same");
    expect(changeKind({ before: "", after: undefined })).toBe("same");
  });

  it("labels a detail key in sentence case", () => {
    expect(detailKeyLabel("company_id")).toBe("Company");
    expect(detailKeyLabel("field_count")).toBe("Field count");
  });

  it("counts the filters that are set", () => {
    expect(filterCount({})).toBe(0);
    expect(filterCount({ path: "research", q: "PAT", from: "2026-11-01" })).toBe(3);
  });
});
