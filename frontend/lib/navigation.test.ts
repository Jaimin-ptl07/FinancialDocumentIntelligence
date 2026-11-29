import { describe, expect, it } from "vitest";

import { SECTIONS, breadcrumbsFor, isActive, sectionOf } from "./navigation";

describe("navigation", () => {
  it("has exactly four sections", () => {
    expect(SECTIONS.map((s) => s.label)).toEqual(["Companies", "Research", "Schemas & Extraction", "Audit log"]);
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
      { label: "Financial data" },
    ]);
    expect(breadcrumbsFor("/companies/c1/reports/d9").map((c) => c.label)).toEqual([
      "Companies",
      "Company",
      "Reports",
      "Report",
    ]);
  });

  it("names records in the other sections", () => {
    expect(breadcrumbsFor("/research/sessions/s1").map((c) => c.label)).toEqual(["Research", "Research session"]);
    expect(breadcrumbsFor("/research/conv-1").map((c) => c.label)).toEqual(["Research", "Conversation"]);
    expect(breadcrumbsFor("/schemas/x").map((c) => c.label)).toEqual(["Schemas & Extraction", "Schema"]);
    expect(breadcrumbsFor("/audit")).toEqual([{ label: "Audit log" }]);
  });

  it("has no trail outside the four sections", () => {
    expect(breadcrumbsFor("/login")).toEqual([]);
  });
});
