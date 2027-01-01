import { describe, expect, it } from "vitest";

import { ADMIN_SECTIONS, NAV_GROUPS, SECTIONS, breadcrumbsFor, isActive, navGroupsFor, sectionOf } from "./navigation";

describe("navigation", () => {
  it("has the four sections every analyst sees", () => {
    expect(SECTIONS.map((s) => s.label)).toEqual(["Companies", "Research", "Schemas & Extraction", "Audit log"]);
  });

  it("groups them by what the analyst is doing", () => {
    expect(NAV_GROUPS.map((g) => [g.label, g.items.map((s) => s.label)])).toEqual([
      ["Analyze", ["Companies", "Research"]],
      ["Data", ["Schemas & Extraction", "Audit log"]],
      ["Configure", ["Prompts & models", "Processing"]],
    ]);
  });

  it("gives an analyst no Configure group, and an admin all three", () => {
    expect(navGroupsFor(false).map((g) => g.label)).toEqual(["Analyze", "Data"]);
    expect(navGroupsFor(true).map((g) => g.label)).toEqual(["Analyze", "Data", "Configure"]);
  });

  it("matches a section by path segment, not by prefix", () => {
    expect(isActive("/schemas/abc", "/schemas")).toBe(true);
    expect(isActive("/schemasx", "/schemas")).toBe(false);
  });

  it("files a Report opened outside its Company under Companies", () => {
    expect(sectionOf("/documents/doc-1")?.label).toBe("Companies");
  });

  it("builds the trail for a Company's page, ending on the page itself", () => {
    expect(breadcrumbsFor("/companies/c1/financials")).toEqual([
      { label: "Companies", href: "/companies" },
      { label: "Company", href: "/companies/c1", companyId: "c1" },
      { label: "Financials" },
    ]);
    expect(breadcrumbsFor("/companies/c1/reports/d9")).toEqual([
      { label: "Companies", href: "/companies" },
      { label: "Company", href: "/companies/c1", companyId: "c1" },
      { label: "Reports", href: "/companies/c1/reports" },
      { label: "Report" },
    ]);
    // The Overview is the Company crumb itself; each other tab is named.
    expect(breadcrumbsFor("/companies/c1")).toEqual([
      { label: "Companies", href: "/companies" },
      { label: "Company", companyId: "c1" },
    ]);
    expect(breadcrumbsFor("/companies/c1/reports").map((c) => c.label)).toEqual(["Companies", "Company", "Reports"]);
    expect(breadcrumbsFor("/companies/c1/activity").map((c) => c.label)).toEqual(["Companies", "Company", "Activity"]);
  });

  it("names records in the other sections", () => {
    expect(breadcrumbsFor("/research/sessions/s1").map((c) => c.label)).toEqual(["Research", "Research session"]);
    expect(breadcrumbsFor("/research/conv-1").map((c) => c.label)).toEqual(["Research", "Conversation"]);
    expect(breadcrumbsFor("/schemas/x").map((c) => c.label)).toEqual(["Schemas & Extraction", "Schema"]);
    expect(breadcrumbsFor("/audit")).toEqual([{ label: "Audit log" }]);
  });

  it("keeps the admin-only sections apart from the four, with their own trails", () => {
    expect(ADMIN_SECTIONS.map((s) => [s.label, s.href])).toEqual([
      ["Prompts & models", "/prompts"],
      ["Processing", "/processing"],
    ]);
    expect(sectionOf("/prompts")?.label).toBe("Prompts & models");
    expect(breadcrumbsFor("/prompts")).toEqual([{ label: "Prompts & models" }]);
    expect(breadcrumbsFor("/processing")).toEqual([{ label: "Processing" }]);
    expect(breadcrumbsFor("/processing/b1")).toEqual([{ label: "Processing", href: "/processing" }, { label: "Batch" }]);
  });

  it("has no trail outside the four sections", () => {
    expect(breadcrumbsFor("/login")).toEqual([]);
  });
});
