"use client";

/** Companies: where an analyst starts (ADR-0028). A summary of the list, a
 *  search across every name and code a Company is known by, filters kept in
 *  the address, and a table whose rows open a preview beside it.
 *
 *  The list endpoint carries a Company's name, CIN, sector, filing count,
 *  latest Fiscal year and last activity. Exchange codes and extraction
 *  status are looked up per row once it is on screen (`list/data.ts`), and
 *  Workspace membership per Workspace; the page says so wherever a number
 *  depends on lookups that are still coming in. */

import { keepPreviousData, useQueries, useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import { CreateCompanyDialog } from "@/components/companies/CompanyForm";
import { AwaitingBanner } from "@/components/companies/list/AwaitingBanner";
import { ActivityCell, NameCell, RowActions, StatusCell } from "@/components/companies/list/cells";
import { CompanyPreview } from "@/components/companies/list/CompanyPreview";
import {
  EXTRACTION_LABELS,
  type Extraction,
  extractionOf,
  knownWithoutLookup,
  plainError,
  reportsQuery,
  useNarrowWindow,
} from "@/components/companies/list/data";
import { type ChipOption, FilterBar } from "@/components/companies/list/FilterBar";
import { SummaryStrip } from "@/components/companies/list/SummaryStrip";
import { UploadFiling } from "@/components/companies/list/UploadFiling";
import { useListParams } from "@/components/companies/list/useListParams";
import { NewWorkspaceDialog, useWorkspaces } from "@/components/companies/list/workspaces";
import { Button } from "@/components/ui/Button";
import { Identifier } from "@/components/ui/CopyButton";
import { type DataColumn, DataTable } from "@/components/ui/DataTable";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageTitle } from "@/components/ui/Feedback";
import type { CompanySummary } from "@/lib/api/schema";
import { getWorkspace, listAwaitingConfirmation, listCompanies } from "@/lib/api/v1client";
import { formatFiscalYear } from "@/lib/format";

const NOT_STARTED: Extraction = extractionOf([]);

/** Failed first when sorted: the rows that need someone. */
const STATUS_ORDER = { failed: 0, in_progress: 1, not_started: 2, extracted: 3 } as const;

const distinct = (values: (string | null | undefined)[]) =>
  [...new Set(values.filter((v): v is string => Boolean(v)))].sort((a, b) => a.localeCompare(b));

export default function CompaniesPage() {
  const router = useRouter();
  const { filters, set, text, setText, q, clear, workspaceId, setWorkspace } = useListParams();
  const [adding, setAdding] = useState(false);
  const [namingWorkspace, setNamingWorkspace] = useState(false);
  const [upload, setUpload] = useState<{ companyId: string; open: boolean } | null>(null);

  const companies = useQuery({
    queryKey: ["companies", q],
    queryFn: () => listCompanies(q || undefined),
    // Typing narrows the rows in place rather than flashing a skeleton.
    placeholderData: keepPreviousData,
  });
  const workspaces = useWorkspaces();
  const workspace = useQuery({
    queryKey: ["workspace", workspaceId],
    queryFn: () => getWorkspace(workspaceId!),
    enabled: Boolean(workspaceId),
  });
  const awaiting = useQuery({ queryKey: ["awaiting-confirmation"], queryFn: listAwaitingConfirmation });

  const listed = useMemo(() => companies.data?.companies ?? [], [companies.data]);
  const members = useMemo(
    () => (workspaceId && workspace.data ? new Set(workspace.data.companies.map((c) => c.id)) : null),
    [workspaceId, workspace.data],
  );
  /** In the Workspace (or all of them), before the chips narrow it. */
  const scoped = useMemo(() => listed.filter((c) => !members || members.has(c.id)), [listed, members]);
  const narrowed = useMemo(
    () =>
      scoped.filter(
        (c) =>
          (!filters.sector || c.sector === filters.sector) &&
          (!filters.fy || formatFiscalYear(c.latest_fiscal_year) === formatFiscalYear(filters.fy)),
      ),
    [scoped, filters.sector, filters.fy],
  );

  // Extraction status, per Company, as far as it is known. The cells ask for
  // it row by row; a status filter needs it for every row, so it asks too.
  const lookups = useQueries({
    queries: narrowed.map((c) => ({
      ...reportsQuery(c.id),
      enabled: filters.status !== null && !knownWithoutLookup(c),
    })),
  });
  const extraction = new Map<string, Extraction>();
  let unknown = 0;
  let unavailable = 0;
  narrowed.forEach((c, i) => {
    const lookup = lookups[i];
    if (knownWithoutLookup(c)) extraction.set(c.id, NOT_STARTED);
    else if (lookup?.data) extraction.set(c.id, extractionOf(lookup.data.reports));
    else if (lookup?.isError) unavailable += 1;
    else unknown += 1;
  });
  const rows = filters.status ? narrowed.filter((c) => extraction.get(c.id)?.state === filters.status) : narrowed;
  const checking = filters.status !== null && unknown > 0;

  const sectors: ChipOption[] = distinct([...scoped.map((c) => c.sector), filters.sector]).map((s) => ({ value: s, label: s }));
  const fiscalYears: ChipOption[] = distinct([...scoped.map((c) => c.latest_fiscal_year), filters.fy])
    .map((fy) => ({ value: fy, label: formatFiscalYear(fy) }))
    .reverse();
  const workspaceList = workspaces.data?.workspaces ?? [];
  const workspaceOptions =
    workspaceId && workspace.data && !workspaceList.some((w) => w.id === workspaceId)
      ? [...workspaceList, { id: workspace.data.id, name: workspace.data.name }]
      : workspaceList;

  const filtering = Boolean(q || text.trim() || filters.sector || filters.fy || filters.status);
  const loading = companies.isPending || (Boolean(workspaceId) && workspace.isPending) || (checking && rows.length === 0);
  const failure = companies.isError ? companies.error : workspaceId && workspace.isError ? workspace.error : null;
  const nothingYet = !loading && !failure && !filtering && rows.length === 0;

  const openUpload = (companyId: string) => {
    set({ preview: null });
    setUpload({ companyId, open: true });
  };

  const hasWorkspaces = workspaceList.length > 0;
  const narrow = useNarrowWindow();
  const columns: DataColumn<CompanySummary>[] = [
    {
      key: "name",
      header: "Company",
      pinned: true,
      sortValue: (c) => c.name,
      cell: (c) => <NameCell company={c} />,
    },
    {
      key: "cin",
      header: "CIN",
      // 21 characters of mono: the first column to give way on a narrow
      // window. It stays in the Columns menu and in the preview.
      defaultHidden: narrow,
      sortValue: (c) => c.cin,
      cell: (c) => <Identifier value={c.cin} label="CIN" />,
    },
    {
      key: "sector",
      header: "Sector",
      isEmpty: (c) => !c.sector,
      sortValue: (c) => c.sector ?? null,
      cell: (c) =>
        c.sector ? (
          <span title={c.sector} className="block max-w-48 truncate">
            {c.sector}
          </span>
        ) : (
          <span className="text-fg-subtle">—</span>
        ),
    },
    { key: "filings", header: "Filings", numeric: true, sortValue: (c) => c.report_count, cell: (c) => c.report_count },
    {
      key: "latest",
      header: "Latest FY",
      isEmpty: (c) => !c.latest_fiscal_year,
      sortValue: (c) => (c.latest_fiscal_year ? formatFiscalYear(c.latest_fiscal_year) : null),
      cell: (c) =>
        c.latest_fiscal_year ? (
          <span className="tabular whitespace-nowrap">{formatFiscalYear(c.latest_fiscal_year)}</span>
        ) : (
          <span className="text-fg-subtle">—</span>
        ),
    },
    {
      key: "status",
      header: "Extraction",
      sortValue: (c) => {
        const state = extraction.get(c.id)?.state;
        return state ? STATUS_ORDER[state] : null;
      },
      cell: (c) => <StatusCell company={c} />,
    },
    {
      key: "activity",
      header: "Last activity",
      sortValue: (c) => (c.last_activity_at ? new Date(c.last_activity_at) : null),
      cell: (c) => <ActivityCell at={c.last_activity_at} />,
    },
  ];

  // Nothing to search or filter before the first Company exists.
  const toolbar = nothingYet && !workspaceId ? undefined : (
    <FilterBar
      text={text}
      onText={setText}
      sector={filters.sector}
      sectors={sectors}
      onSector={(sector) => set({ sector })}
      fy={filters.fy}
      fiscalYears={fiscalYears}
      onFy={(fy) => set({ fy })}
      status={filters.status}
      onStatus={(status) => set({ status })}
      workspaceId={workspaceId}
      workspaces={workspaceOptions}
      onWorkspace={setWorkspace}
      onNewWorkspace={() => setNamingWorkspace(true)}
      filtering={filtering}
      onClear={clear}
    />
  );

  const addCompany = (variant: "primary" | "secondary") => (
    <Button variant={variant} onClick={() => setAdding(true)}>
      Add company
    </Button>
  );

  return (
    <div className="flex flex-col gap-6 p-6 lg:p-8">
      <PageTitle
        title="Companies"
        description="Every company you follow, its filings, and how far each has been read."
        // One primary action in view: while the list is empty, it is the
        // empty state's.
        actions={addCompany(nothingYet && !workspaceId ? "secondary" : "primary")}
      />

      <AwaitingBanner reports={awaiting.data?.reports ?? []} />

      {failure || (!loading && rows.length === 0) ? null : (
        <SummaryStrip companies={rows} extraction={extraction} loading={loading} />
      )}

      <DataTable
        caption="Companies"
        tableId="companies"
        columns={columns}
        rows={rows}
        rowKey={(c) => c.id}
        rowLabel={(c) => c.name}
        initialSort={{ key: "name", direction: "ascending" }}
        loading={loading}
        error={failure ? (plainError(failure) ?? true) : null}
        onRetry={() => void (companies.isError ? companies.refetch() : workspace.refetch())}
        selectedKey={filters.preview}
        onRowOpen={(c) => router.push(`/companies/${c.id}`)}
        onRowClick={(c) => set({ preview: c.id })}
        rowActions={(c) => <RowActions company={c} hasWorkspaces={hasWorkspaces} onUpload={(company) => openUpload(company.id)} />}
        toolbar={toolbar}
        empty={
          filtering ? (
            <EmptyState
              title="No companies match"
              description={
                unavailable > 0
                  ? `Nothing matches the search and filters. Extraction status did not load for ${unavailable} ${unavailable === 1 ? "company" : "companies"}, so they are not shown.`
                  : "Nothing matches the search and filters. A company is found by any name, alias, NSE or BSE code, ISIN or CIN."
              }
              action={<Button onClick={clear}>Clear filters</Button>}
            />
          ) : workspaceId ? (
            <EmptyState
              title="This workspace has no companies yet"
              description="Add companies to it from the full list: point at a row and choose Workspaces."
              action={<Button onClick={() => setWorkspace(null)}>Show all companies</Button>}
            />
          ) : (
            <EmptyState
              title="No companies yet"
              description="Add a company to start uploading its annual reports and asking questions about them."
              action={addCompany("primary")}
            />
          )
        }
      />

      {filters.status && rows.length > 0 && (checking || unavailable > 0) ? (
        <p role="status" className="-mt-3 text-xs text-fg-muted">
          {checking
            ? `Checking extraction status for ${unknown} more ${unknown === 1 ? "company" : "companies"}. Rows appear as each is known.`
            : `Extraction status did not load for ${unavailable} ${unavailable === 1 ? "company" : "companies"}; they are not shown under "${EXTRACTION_LABELS[filters.status]}".`}
        </p>
      ) : null}

      {filters.preview ? (
        <CompanyPreview
          companyId={filters.preview}
          summary={listed.find((c) => c.id === filters.preview) ?? null}
          listReady={!companies.isPending}
          onClose={() => set({ preview: null })}
          onUpload={() => openUpload(filters.preview!)}
        />
      ) : null}

      {upload ? (
        <UploadFiling
          key={upload.companyId}
          companyId={upload.companyId}
          open={upload.open}
          onClose={() => setUpload({ ...upload, open: false })}
        />
      ) : null}
      {adding ? <CreateCompanyDialog onClose={() => setAdding(false)} /> : null}
      {namingWorkspace ? (
        <NewWorkspaceDialog onClose={() => setNamingWorkspace(false)} onCreated={(w) => setWorkspace(w.id)} />
      ) : null}
    </div>
  );
}
