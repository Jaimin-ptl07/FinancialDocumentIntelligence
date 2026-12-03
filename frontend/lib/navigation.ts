/** The app's four sections (#82, ADR-0017) and the breadcrumb trail for any
 *  path under them. Pure data and functions, so the rail, the breadcrumbs
 *  and their tests agree on one list. */

export interface Section {
  href: string;
  label: string;
  /** Drawn in the collapsed rail; the label stays as hidden text. */
  glyph: string;
}

/** Exactly four. Named by what the analyst does there. */
export const SECTIONS: readonly Section[] = [
  { href: "/companies", label: "Companies", glyph: "▦" },
  { href: "/research", label: "Research", glyph: "◎" },
  { href: "/schemas", label: "Schemas & Extraction", glyph: "▤" },
  { href: "/audit", label: "Audit log", glyph: "☰" },
] as const;

/** Sections only an admin sees, drawn after the four (the rail asks
 *  lib/llmRegistry `useRegistryAccess`). Not counted among the four: an
 *  analyst's navigation is unchanged. */
export const ADMIN_SECTIONS: readonly Section[] = [
  { href: "/prompts", label: "Prompts & models", glyph: "¶" },
] as const;

/** `/schemas` must not light up for a path that merely starts with the same
 *  letters (`/schemasx`), only for itself and what is under it. */
export const isActive = (pathname: string, href: string) =>
  pathname === href || pathname.startsWith(`${href}/`);

/** Which section a path belongs to. A Report opened outside its Company
 *  (`/documents/[docId]`) belongs to Companies. */
export function sectionOf(pathname: string): Section | undefined {
  if (isActive(pathname, "/documents")) return SECTIONS[0];
  return [...SECTIONS, ...ADMIN_SECTIONS].find((s) => isActive(pathname, s.href));
}

export interface Crumb {
  label: string;
  /** Absent on the last crumb (the page itself). */
  href?: string;
  /** For a crumb whose label is a record's name, resolved by the caller
   *  (e.g. a Company's name); `label` is the fallback until it is known. */
  companyId?: string;
}

/** The labels of a Company's own pages (components/companies/CompanyShell).
 *  Its Filings are the Company page itself; `reports/[docId]` opens one. The
 *  Extraction and Research-reports pages are no longer tabs (#83) but still
 *  answer at their addresses until #86/#87 and #84 move them. */
const COMPANY_PAGES: Record<string, string> = {
  reports: "Filings",
  financials: "Financials",
  extraction: "Extraction",
  research: "Research",
  "research-reports": "Research reports",
};

export function breadcrumbsFor(pathname: string): Crumb[] {
  const section = sectionOf(pathname);
  if (!section) return [];
  const parts = pathname.split("/").filter(Boolean);
  const crumbs: Crumb[] = [{ label: section.label, href: section.href }];

  if (parts[0] === "companies" && parts[1]) {
    const base = `/companies/${parts[1]}`;
    crumbs.push({ label: "Company", href: base, companyId: parts[1] });
    if (parts[2] && COMPANY_PAGES[parts[2]]) {
      crumbs.push({ label: COMPANY_PAGES[parts[2]], href: parts[2] === "reports" ? base : `${base}/${parts[2]}` });
      if (parts[2] === "reports" && parts[3]) crumbs.push({ label: "Report" });
    }
  } else if (parts[0] === "documents" && parts[1]) {
    crumbs.push({ label: "Report" });
  } else if (parts[0] === "research" && parts[1] === "sessions" && parts[2]) {
    crumbs.push({ label: "Research session" });
  } else if (parts[0] === "research" && parts[1]) {
    crumbs.push({ label: "Conversation" });
  } else if (parts[0] === "schemas" && parts[1]) {
    crumbs.push({ label: "Schema" });
  }

  // The last crumb is the page itself: not a link.
  const last = crumbs[crumbs.length - 1];
  crumbs[crumbs.length - 1] = { ...last, href: undefined };
  return crumbs;
}
