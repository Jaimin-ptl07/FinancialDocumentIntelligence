"use client";

/** The cells of the Companies table that look something up per row. Each
 *  asks only once its row is near the screen, and shows a small skeleton
 *  until the answer is in. */

import { useQuery } from "@tanstack/react-query";
import { ExternalLink, FileUp, FolderPlus, MessageSquareText } from "lucide-react";
import Link from "next/link";

import { IconButton, buttonClass } from "@/components/ui/Button";
import { Menu, MenuContent, MenuTrigger } from "@/components/ui/Menu";
import { Skeleton } from "@/components/ui/Skeleton";
import { ExtractionPill, StatusPill } from "@/components/ui/StatusPill";
import { Tooltip } from "@/components/ui/Tooltip";
import type { CompanySummary } from "@/lib/api/schema";
import { formatDateTime, formatRelative } from "@/lib/format";
import { extractionOf, identifiersQuery, knownWithoutLookup, listingsOf, plainError, reportsQuery, useSeen } from "./data";
import { MembershipMenuItems } from "./workspaces";

/** The Company's name, linking to its page, with its exchange codes beneath
 *  once known. */
export function NameCell({ company }: { company: CompanySummary }) {
  const [ref, seen] = useSeen<HTMLDivElement>();
  const identifiers = useQuery({ ...identifiersQuery(company.id), enabled: seen });
  const listings = listingsOf(identifiers.data?.identifiers ?? []).filter((l) => l.label !== "ISIN");
  return (
    <div ref={ref} className="flex min-w-0 max-w-80 flex-col py-1.5">
      <Link
        href={`/companies/${company.id}`}
        title={company.name}
        className="focus-ring truncate rounded-sm font-medium text-fg hover:text-accent"
      >
        {company.name}
      </Link>
      {identifiers.isPending ? (
        <span className="flex h-4 items-center">
          <Skeleton width="5rem" height="0.625rem" />
        </span>
      ) : listings.length > 0 ? (
        <span className="truncate font-mono text-xs text-fg-muted">
          {listings.map((l) => `${l.label}: ${l.value}`).join("   ")}
        </span>
      ) : null}
    </div>
  );
}

/** How far the Company's filings have been read. */
export function StatusCell({ company }: { company: CompanySummary }) {
  const [ref, seen] = useSeen<HTMLSpanElement>();
  const settled = knownWithoutLookup(company);
  const reports = useQuery({ ...reportsQuery(company.id), enabled: seen && !settled });
  if (settled) return <ExtractionPill state="not_started" title="No filings uploaded yet" />;
  if (reports.data) {
    const extraction = extractionOf(reports.data.reports);
    return <ExtractionPill state={extraction.state} title={extraction.detail} />;
  }
  if (reports.isError) {
    return (
      <StatusPill tone="neutral" title={`The filings did not load: ${plainError(reports.error) ?? "try again"}`}>
        Unknown
      </StatusPill>
    );
  }
  return (
    <span ref={ref} className="inline-flex">
      <Skeleton width="5.5rem" height="1.25rem" />
    </span>
  );
}

export function ActivityCell({ at }: { at: string | null }) {
  if (!at) return <span className="text-fg-subtle">—</span>;
  return (
    <time dateTime={at} title={formatDateTime(at)} className="whitespace-nowrap text-fg-muted">
      {formatRelative(at)}
    </time>
  );
}

/** What a row offers on hover or focus. */
export function RowActions({
  company,
  hasWorkspaces,
  onUpload,
}: {
  company: CompanySummary;
  hasWorkspaces: boolean;
  onUpload: (company: CompanySummary) => void;
}) {
  const icon = buttonClass("ghost", "sm", "btn-icon");
  return (
    <>
      <Tooltip content="Open">
        <Link href={`/companies/${company.id}`} aria-label={`Open ${company.name}`} className={icon}>
          <ExternalLink aria-hidden="true" className="size-3.5" />
        </Link>
      </Tooltip>
      <Tooltip content="Research this company">
        <Link
          href={`/research?company=${encodeURIComponent(company.id)}`}
          aria-label={`Research ${company.name}`}
          className={icon}
        >
          <MessageSquareText aria-hidden="true" className="size-3.5" />
        </Link>
      </Tooltip>
      <Tooltip content="Upload filing">
        <IconButton label={`Upload a filing for ${company.name}`} title="" size="sm" onClick={() => onUpload(company)}>
          <FileUp aria-hidden="true" className="size-3.5" />
        </IconButton>
      </Tooltip>
      {hasWorkspaces ? (
        <Menu>
          <Tooltip content="Workspaces">
            <MenuTrigger asChild>
              <IconButton label={`Workspaces with ${company.name}`} title="" size="sm">
                <FolderPlus aria-hidden="true" className="size-3.5" />
              </IconButton>
            </MenuTrigger>
          </Tooltip>
          {/* The menu is drawn in a portal, but its clicks still bubble to
              the row through React: they are not a click on the row. */}
          <MenuContent align="end" onClick={(e) => e.stopPropagation()}>
            <MembershipMenuItems companyId={company.id} companyName={company.name} />
          </MenuContent>
        </Menu>
      ) : null}
    </>
  );
}
