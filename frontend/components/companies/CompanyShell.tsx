"use client";

/** A Company's frame (ADR-0028, plan decision 6): who it is -- name, exchange
 *  codes, CIN and ISIN (each copyable), sector, the workspaces it is in --
 *  what can be done with it (Research, Upload report, Edit), and its five
 *  tabs: Overview, Reports, Financials, Research, Activity.
 *
 *  A Report opened from it (`reports/[docId]`) is a full-height tool, so the
 *  frame steps aside there; the breadcrumb still leads back. */

import { useQueries, useQuery } from "@tanstack/react-query";
import { MessagesSquare, MoreHorizontal, Upload } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";

import { EditCompanyDialog } from "@/components/companies/CompanyForm";
import { FilingUploadsProvider, useFilingUploadDrawer } from "@/components/companies/FilingUploads";
import { Button, IconButton, buttonClass } from "@/components/ui/Button";
import { cn } from "@/components/ui/cn";
import { Identifier } from "@/components/ui/CopyButton";
import { ErrorState } from "@/components/ui/Feedback";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/Menu";
import { Skeleton } from "@/components/ui/Skeleton";
import type { Identifier as CompanyIdentifier } from "@/lib/api/schema";
import { getCompany, getWorkspace, listIdentifiers, listSchemas, listWorkspaces } from "@/lib/api/v1client";
import { companyExtractionHref } from "@/lib/extraction";

export const COMPANY_TABS: readonly { slug: string; label: string; also: readonly string[] }[] = [
  { slug: "", label: "Overview", also: [] },
  { slug: "reports", label: "Reports", also: [] },
  { slug: "financials", label: "Financials", also: [] },
  // Research reports are no longer a tab, but belong to Research.
  { slug: "research", label: "Research", also: ["research-reports"] },
  { slug: "activity", label: "Activity", also: [] },
];

const EXCHANGE_LABEL: Record<string, string> = { nse_symbol: "NSE", bse_code: "BSE" };

export function CompanyShell({ companyId, children }: { companyId: string; children: React.ReactNode }) {
  const pathname = usePathname();
  const base = `/companies/${companyId}`;
  const [current = "", record] = pathname.slice(base.length).split("/").slice(1);
  const viewer = current === "reports" && Boolean(record);

  return (
    <FilingUploadsProvider companyId={companyId}>
      {viewer ? (
        children
      ) : (
        <div className="flex min-h-[calc(100dvh-var(--chrome-h))] flex-col">
          <CompanyHeader companyId={companyId} current={current} />
          <div className="min-h-0 flex-1">{children}</div>
        </div>
      )}
    </FilingUploadsProvider>
  );
}

function CompanyHeader({ companyId, current }: { companyId: string; current: string }) {
  const company = useQuery({ queryKey: ["company", companyId], queryFn: () => getCompany(companyId) });
  const identifiers = useQuery({ queryKey: ["identifiers", companyId], queryFn: () => listIdentifiers(companyId) });
  const [editing, setEditing] = useState(false);
  const { openUpload } = useFilingUploadDrawer();
  const base = `/companies/${companyId}`;
  const known = identifiers.data?.identifiers ?? [];
  const exchanges = known.filter((i) => EXCHANGE_LABEL[i.type]);

  return (
    <header className="border-b border-line bg-surface-1 px-6 pt-5 lg:px-8">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0 flex-1">
          {company.isPending ? (
            <div aria-busy="true" className="flex flex-col gap-2">
              <span className="sr-only">Loading the company</span>
              <Skeleton width="22rem" height="2rem" />
              <Skeleton width="30rem" height="1rem" />
            </div>
          ) : company.isError ? (
            <h1 className="text-xl font-semibold tracking-tight text-fg">Company not found</h1>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <h1 className="text-xl font-semibold tracking-tight text-fg">{company.data.name}</h1>
                {exchanges.map((i) => (
                  <Ticker key={i.id} identifier={i} />
                ))}
              </div>
              <CompanyFacts companyId={companyId} cin={company.data.cin} sector={company.data.sector} identifiers={known} />
            </>
          )}
        </div>
        {company.data ? (
          <div className="flex shrink-0 items-center gap-2">
            <Link href={`/research?company=${encodeURIComponent(companyId)}`} className={buttonClass("secondary")}>
              <MessagesSquare aria-hidden="true" className="size-4" />
              New research
            </Link>
            <Button variant="primary" onClick={() => openUpload()}>
              <Upload aria-hidden="true" className="size-4" />
              Upload report
            </Button>
            <MoreActions companyId={companyId} onEdit={() => setEditing(true)} />
          </div>
        ) : null}
      </div>
      {company.isError ? (
        <ErrorState
          className="mt-3"
          title="This company did not load"
          error={company.error}
          onRetry={() => void company.refetch()}
          retrying={company.isRefetching}
        />
      ) : null}
      <nav aria-label="Company sections" className="-mx-3 mt-4">
        <ul className="flex gap-1 overflow-x-auto">
          {COMPANY_TABS.map((t) => {
            const active = t.slug === current || t.also.includes(current);
            return (
              <li key={t.slug} className="shrink-0">
                <Link
                  href={t.slug ? `${base}/${t.slug}` : base}
                  aria-current={active ? "page" : undefined}
                  className={cn(
                    "transition-ui focus-ring block border-b-2 px-3 py-2 text-sm",
                    active
                      ? "border-accent font-medium text-fg"
                      : "border-transparent text-fg-muted hover:border-line-strong hover:text-fg",
                  )}
                >
                  {t.label}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      {editing && company.data ? <EditCompanyDialog company={company.data} onClose={() => setEditing(false)} /> : null}
    </header>
  );
}

/** An exchange code beside the name: "NSE TCS". */
function Ticker({ identifier }: { identifier: CompanyIdentifier }) {
  const exchange = EXCHANGE_LABEL[identifier.type];
  return (
    <span className="inline-flex items-center gap-1.5 rounded-sm border border-line bg-surface-2 py-0.5 pl-1.5 pr-0.5 text-xs text-fg-muted">
      {exchange}
      <Identifier value={identifier.value} label={`${exchange} code`} />
    </span>
  );
}

/** The identifiers row under the name. Each is labelled; nothing is shown
 *  for an identifier the Company does not have. */
function CompanyFacts({
  companyId,
  cin,
  sector,
  identifiers,
}: {
  companyId: string;
  cin: string;
  sector: string | null | undefined;
  identifiers: readonly CompanyIdentifier[];
}) {
  const isins = identifiers.filter((i) => i.type === "isin");
  const aliases = identifiers.filter((i) => i.type === "alias").map((i) => i.value);
  const workspaces = useCompanyWorkspaces(companyId);
  return (
    <dl className="mt-2 flex flex-wrap items-center gap-x-5 gap-y-1 text-sm">
      <Fact term="CIN">
        <Identifier value={cin} label="CIN" />
      </Fact>
      {isins.map((i) => (
        <Fact key={i.id} term="ISIN">
          <Identifier value={i.value} label="ISIN" />
        </Fact>
      ))}
      {sector ? <Fact term="Sector">{sector}</Fact> : null}
      {workspaces.length ? (
        <Fact term={workspaces.length === 1 ? "Workspace" : "Workspaces"}>
          <span className="flex flex-wrap gap-x-2">
            {workspaces.map((w, i) => (
              <Link
                key={w.id}
                href={`/companies?workspace=${encodeURIComponent(w.id)}`}
                className="focus-ring rounded-sm text-fg underline-offset-2 hover:underline"
              >
                {w.name}
                {i < workspaces.length - 1 ? "," : ""}
              </Link>
            ))}
          </span>
        </Fact>
      ) : null}
      {aliases.length ? <Fact term="Also known as">{aliases.join(", ")}</Fact> : null}
    </dl>
  );
}

function Fact({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-1.5">
      <dt className="text-xs text-fg-subtle">{term}</dt>
      <dd className="text-fg">{children}</dd>
    </div>
  );
}

/** The workspaces this Company is in. A Company's own payload does not say,
 *  so each workspace is asked (cached; see Backend asks). */
function useCompanyWorkspaces(companyId: string) {
  const all = useQuery({ queryKey: ["workspaces"], queryFn: listWorkspaces });
  const details = useQueries({
    queries: (all.data?.workspaces ?? []).map((w) => ({
      queryKey: ["workspace", w.id],
      queryFn: () => getWorkspace(w.id),
      staleTime: 5 * 60_000,
    })),
  });
  return details
    .map((d) => d.data)
    .filter((w): w is NonNullable<typeof w> => Boolean(w && w.companies.some((c) => c.id === companyId)))
    .map((w) => ({ id: w.id, name: w.name }));
}

function MoreActions({ companyId, onEdit }: { companyId: string; onEdit: () => void }) {
  const router = useRouter();
  const schemas = useQuery({ queryKey: ["extraction-schemas"], queryFn: listSchemas });
  return (
    <Menu>
      <MenuTrigger asChild>
        <IconButton label="More actions" variant="secondary">
          <MoreHorizontal aria-hidden="true" className="size-4" />
        </IconButton>
      </MenuTrigger>
      <MenuContent align="end">
        <MenuItem onSelect={onEdit}>Edit company</MenuItem>
        <MenuItem onSelect={() => router.push(companyExtractionHref(schemas.data?.schemas ?? [], companyId))}>
          Extraction results
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}
