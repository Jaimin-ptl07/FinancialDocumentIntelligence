"use client";

/** Companies: the first thing an Invitee sees (S9, #38). Searchable by any
 *  name, alias, ticker or CIN; narrowed by a Workspace when one is chosen in
 *  the navigation; and it flags Reports waiting for the Invitee to confirm
 *  their Company or Fiscal year. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useDeferredValue, useState } from "react";

import {
  addToWorkspace,
  getWorkspace,
  listAwaitingConfirmation,
  listCompanies,
  listWorkspaces,
  removeFromWorkspace,
} from "@/lib/api/v1client";
import { AddFilingButton } from "@/components/companies/AddFiling";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Table, type Column } from "@/components/ui/Table";
import type { Company } from "@/lib/api/schema";

const COLUMNS: Column<Company>[] = [
  {
    key: "name",
    header: "Company",
    sortValue: (c) => c.name,
    cell: (c) => (
      <Link href={`/companies/${c.id}`} style={{ fontWeight: "var(--weight-semibold)" }}>
        {c.name}
      </Link>
    ),
  },
  {
    key: "cin",
    header: "CIN",
    sortValue: (c) => c.cin,
    cell: (c) => (
      <span className="data" style={{ fontSize: "var(--text-xs)" }}>
        {c.cin}
      </span>
    ),
  },
  { key: "workspaces", header: "Workspaces", cell: (c) => <WorkspaceToggle companyId={c.id} /> },
];

export default function CompaniesPage() {
  const search = useSearchParams();
  const router = useRouter();
  const workspaceId = search.get("workspace");
  const [query, setQuery] = useState(search.get("q") ?? "");
  const deferred = useDeferredValue(query.trim());

  const companies = useQuery({
    queryKey: ["companies", deferred],
    queryFn: () => listCompanies(deferred || undefined),
  });
  const workspace = useQuery({
    queryKey: ["workspace", workspaceId],
    queryFn: () => getWorkspace(workspaceId!),
    enabled: Boolean(workspaceId),
  });
  const awaiting = useQuery({ queryKey: ["awaiting-confirmation"], queryFn: listAwaitingConfirmation });

  const members = workspace.data ? new Set(workspace.data.companies.map((c) => c.id)) : null;
  const rows = (companies.data?.companies ?? []).filter((c) => !members || members.has(c.id));
  const waiting = awaiting.data?.reports ?? [];

  return (
    <>
      <PageHeader
        eyebrow={workspace.data ? `Workspace · ${workspace.data.name}` : "Issuers"}
        title="Companies"
        lede="Start from the issuer: its Reports by Fiscal year, its financial history, and the research on it."
      >
        {workspaceId ? <Button onClick={() => router.push("/companies")}>Show every Company</Button> : null}
        <AddFilingButton />
      </PageHeader>

      <div style={{ padding: "var(--sp-6) var(--sp-8)", maxWidth: "72rem" }}>
        {waiting.length > 0 ? (
          <section
            aria-label="Awaiting confirmation"
            className="sheet-flat"
            style={{ padding: "var(--sp-4)", marginBottom: "var(--sp-6)", background: "var(--state-awaiting-bg)", borderColor: "var(--state-awaiting-line)" }}
          >
            <h2 className="eyebrow">Awaiting your confirmation</h2>
            <p style={{ fontSize: "var(--text-sm)", marginTop: "var(--sp-1)" }}>
              {waiting.length === 1 ? "One Report" : `${waiting.length} Reports`} could not be filed
              with certainty. Confirm or correct each one&apos;s Company and Fiscal year.
            </p>
            <ul style={{ marginTop: "var(--sp-2)" }}>
              {waiting.slice(0, 8).map((r) => (
                <li key={r.doc_id} style={{ fontSize: "var(--text-sm)" }}>
                  <Link
                    href={r.company_id ? `/companies/${r.company_id}/reports?confirm=${r.doc_id}` : `/documents/${r.doc_id}`}
                    style={{ textDecoration: "underline", textUnderlineOffset: "2px" }}
                  >
                    {r.filename ?? r.doc_key ?? r.doc_id}
                  </Link>{" "}
                  <span style={{ color: "var(--ink-soft)" }}>— {r.link_reason ?? r.fiscal_year_reason ?? "needs a check"}</span>
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        <div style={{ maxWidth: "36rem" }}>
          <Input
            id="company-search"
            label="Find a Company"
            type="search"
            value={query}
            placeholder="Name, alias, NSE/BSE code, ISIN or CIN"
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>

        {companies.isError ? (
          <p role="alert" className="sheet" style={{ padding: "var(--sp-4)", marginTop: "var(--sp-4)" }}>
            {(companies.error as Error).message}
          </p>
        ) : null}

        <div style={{ marginTop: "var(--sp-5)" }}>
          <Table
            caption="Companies"
            columns={COLUMNS}
            rows={rows}
            rowKey={(c) => c.id}
            loading={companies.isPending}
            empty={
              companies.isSuccess
                ? deferred
                  ? `No Company matches “${deferred}”.`
                  : workspaceId
                    ? "This Workspace has no Companies yet."
                    : "No Companies are registered yet. Add a filing to start."
                : null
            }
          />
        </div>
      </div>
    </>
  );
}

/** Add a Company to, or take it out of, a Workspace -- optimistically, since
 *  membership is a light, reversible choice. */
function WorkspaceToggle({ companyId }: { companyId: string }) {
  const queryClient = useQueryClient();
  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: listWorkspaces });
  const [open, setOpen] = useState(false);
  const toggle = useMutation({
    mutationFn: async (v: { workspaceId: string; member: boolean }) =>
      v.member ? removeFromWorkspace(v.workspaceId, companyId) : addToWorkspace(v.workspaceId, companyId),
    onMutate: async (v) => {
      const key = ["workspace", v.workspaceId];
      await queryClient.cancelQueries({ queryKey: key });
      const previous = queryClient.getQueryData(key);
      queryClient.setQueryData(key, (old: { companies: { id: string }[] } | undefined) =>
        old
          ? {
              ...old,
              companies: v.member
                ? old.companies.filter((c) => c.id !== companyId)
                : [...old.companies, { id: companyId, cin: "", name: "" }],
            }
          : old,
      );
      return { previous, key };
    },
    onError: (_e, _v, context) => {
      if (context) queryClient.setQueryData(context.key, context.previous);
    },
    onSettled: (_d, _e, v) => void queryClient.invalidateQueries({ queryKey: ["workspace", v.workspaceId] }),
  });
  const list = workspaces.data?.workspaces ?? [];
  if (list.length === 0) return <span style={{ color: "var(--ink-faint)", fontSize: "var(--text-xs)" }}>—</span>;
  return (
    <div>
      <Button style={{ padding: "0 var(--sp-2)", fontSize: "var(--text-xs)" }} aria-expanded={open} onClick={() => setOpen(!open)}>
        Workspaces
      </Button>
      {open ? (
        <ul style={{ marginTop: "var(--sp-1)" }}>
          {list.map((w) => (
            <MembershipRow key={w.id} workspaceId={w.id} name={w.name} companyId={companyId}
              onToggle={(member) => toggle.mutate({ workspaceId: w.id, member })} />
          ))}
        </ul>
      ) : null}
      {toggle.isError ? (
        <p role="alert" style={{ fontSize: "var(--text-xs)" }}>{(toggle.error as Error).message}</p>
      ) : null}
    </div>
  );
}

function MembershipRow({ workspaceId, name, companyId, onToggle }: {
  workspaceId: string; name: string; companyId: string; onToggle: (member: boolean) => void;
}) {
  const workspace = useQuery({ queryKey: ["workspace", workspaceId], queryFn: () => getWorkspace(workspaceId) });
  const member = Boolean(workspace.data?.companies.some((c) => c.id === companyId));
  return (
    <li>
      <label className="flex items-center" style={{ gap: "var(--sp-2)", fontSize: "var(--text-xs)" }}>
        <input type="checkbox" checked={member} disabled={!workspace.data} onChange={() => onToggle(member)} />
        {name}
      </label>
    </li>
  );
}
