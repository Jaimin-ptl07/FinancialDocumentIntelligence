/** The app's navigation (ADR-0028): three groups named by what the analyst
 *  is doing -- Analyze, Data, Configure -- and the breadcrumb trail for any
 *  path under them. Pure data and functions, so the sidebar, the command
 *  palette, the breadcrumbs and their tests agree on one list. */

import { Activity, Building2, History, type LucideIcon, MessagesSquare, SlidersHorizontal, TableProperties } from "lucide-react";

export interface Section {
  href: string;
  label: string;
  /** Drawn beside the label, and alone in the collapsed rail. */
  icon: LucideIcon;
}

export interface NavGroup {
  label: string;
  items: readonly Section[];
  /** Shown to admins only (the sidebar asks lib/llmRegistry). */
  adminOnly?: boolean;
}

/** What every analyst sees, in order. */
export const SECTIONS: readonly Section[] = [
  { href: "/companies", label: "Companies", icon: Building2 },
  { href: "/research", label: "Research", icon: MessagesSquare },
  { href: "/schemas", label: "Schemas & Extraction", icon: TableProperties },
  { href: "/audit", label: "Audit log", icon: History },
] as const;

/** Sections only an admin sees. */
export const ADMIN_SECTIONS: readonly Section[] = [
  { href: "/prompts", label: "Prompts & models", icon: SlidersHorizontal },
  { href: "/processing", label: "Processing", icon: Activity },
] as const;

export const NAV_GROUPS: readonly NavGroup[] = [
  { label: "Analyze", items: [SECTIONS[0], SECTIONS[1]] },
  { label: "Data", items: [SECTIONS[2], SECTIONS[3]] },
  { label: "Configure", items: ADMIN_SECTIONS, adminOnly: true },
] as const;

/** The groups a user sees: an analyst's navigation has no Configure group. */
export const navGroupsFor = (isAdmin: boolean) => NAV_GROUPS.filter((g) => isAdmin || !g.adminOnly);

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
  /** Likewise for an extraction Schema's name. */
  schemaId?: string;
}

/** The labels of a Company's own tabs (components/companies/CompanyShell).
 *  Its Overview is the Company crumb itself; `reports/[docId]` opens one
 *  Report. The Extraction and Research-reports pages are not tabs but still
 *  answer at their addresses. */
const COMPANY_PAGES: Record<string, string> = {
  reports: "Reports",
  financials: "Financials",
  extraction: "Extraction",
  research: "Research",
  "research-reports": "Research reports",
  activity: "Activity",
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
      crumbs.push({ label: COMPANY_PAGES[parts[2]], href: `${base}/${parts[2]}` });
      if (parts[2] === "reports" && parts[3]) crumbs.push({ label: "Report" });
    }
  } else if (parts[0] === "documents" && parts[1]) {
    crumbs.push({ label: "Report" });
  } else if (parts[0] === "research" && parts[1] === "sessions" && parts[2]) {
    crumbs.push({ label: "Research session" });
  } else if (parts[0] === "research" && parts[1]) {
    crumbs.push({ label: "Conversation" });
  } else if (parts[0] === "schemas" && parts[1]) {
    crumbs.push({ label: "Schema", schemaId: parts[1] });
  } else if (parts[0] === "processing" && parts[1]) {
    crumbs.push({ label: "Batch" });
  }

  // The last crumb is the page itself: not a link.
  const last = crumbs[crumbs.length - 1];
  crumbs[crumbs.length - 1] = { ...last, href: undefined };
  return crumbs;
}
