"use client";

/** `/prompts` (R6, spec 2026-12-02 sec 5.6): every LLM Operation -- its live
 *  prompt(s), its live model and deployment, and each pending draft with
 *  where it stands at the gate. Admins only: anyone else is told so, and the
 *  operations are never asked for.
 *
 *  Choosing an operation selects it in the address (`/prompts?op=<name>`),
 *  so a reload keeps it. With nothing selected the operations are a full
 *  table; with one selected (and an editor passed as `children`) they are a
 *  narrow list on the left and the editor sits beside it. */

import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { type ReactNode, useMemo, useState } from "react";

import type { RegistryDraftSummary, RegistryOperation } from "@/lib/api/schema";
import { listRegistryOperations } from "@/lib/api/v1client";
import {
  confirmLeave,
  draftTitle,
  gateLabel,
  isFromCode,
  registryOperationsKey,
  sharedPrompts,
  useRegistryAccess,
  useSessionGeneration,
} from "@/lib/llmRegistry";
import {
  Button,
  DataTable,
  EmptyState,
  ErrorState,
  PageTitle,
  Search,
  Skeleton,
  StatusPill,
  buttonClass,
  cn,
  type DataColumn,
} from "@/components/ui";
import { GATE_TONE } from "./EvalPanel";

export const operationHref = (operation: string) => `/prompts?op=${encodeURIComponent(operation)}`;

const matches = (o: RegistryOperation, query: string) => {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [o.operation, o.model?.model, o.model?.deployment, ...o.prompts.map((p) => p.name)]
    .some((text) => text?.toLowerCase().includes(q));
};

export function GatePill({ draft }: { draft: RegistryDraftSummary }) {
  const gate = gateLabel(draft);
  return (
    <StatusPill tone={GATE_TONE[gate.state]} title={draft.gate.problems.length > 0 ? draft.gate.problems.join("; ") : undefined}>
      {gate.label}
    </StatusPill>
  );
}

export function OperationList({ selected = null, children }: {
  selected?: string | null;
  /** The selected operation's editor: drawn beside a narrow list. */
  children?: ReactNode;
}) {
  const access = useRegistryAccess();
  const generation = useSessionGeneration();
  const router = useRouter();
  const [query, setQuery] = useState("");
  const operations = useQuery({
    queryKey: registryOperationsKey(generation),
    queryFn: listRegistryOperations,
    enabled: access.isAdmin,
  });
  const all = useMemo(() => operations.data ?? [], [operations.data]);
  const shared = useMemo(() => sharedPrompts(all), [all]);
  const shown = useMemo(() => all.filter((o) => matches(o, query)), [all, query]);
  const split = Boolean(selected && children);

  const leaving = (e: { preventDefault: () => void }) => {
    if (!confirmLeave()) e.preventDefault();
  };

  const columns: DataColumn<RegistryOperation>[] = [
    {
      key: "operation", header: "Operation", pinned: true, sortValue: (o) => o.operation,
      cell: (o) => (
        <div className="flex flex-wrap items-center gap-2 py-2">
          <Link href={operationHref(o.operation)} aria-current={o.operation === selected ? "location" : undefined}
            onClick={leaving}
            className="focus-ring rounded-sm font-mono text-sm font-medium text-fg hover:text-accent">
            {o.operation}
          </Link>
          {o.review_only ? <StatusPill title="No eval gates this operation; the admin's review does">Review only</StatusPill> : null}
        </div>
      ),
    },
    {
      key: "prompt", header: "Live prompt",
      cell: (o) => (o.prompts.length === 0 ? <span className="text-fg-subtle">—</span> : (
        <div className="flex flex-col gap-1 py-2">
          {o.prompts.map((p) => (
            <div key={p.name}>
              <span className="font-mono text-xs text-fg">{p.name} v{p.version}</span>
              {shared.get(o.operation)?.get(p.name) ? (
                <span className="block text-xs text-fg-muted">Shared with {shared.get(o.operation)!.get(p.name)!.join(", ")}</span>
              ) : null}
            </div>
          ))}
        </div>
      )),
    },
    {
      key: "model", header: "Model (deployment)", sortValue: (o) => o.model?.model,
      cell: (o) => (o.model
        ? <span className="font-mono text-xs text-fg">{o.model.model} ({o.model.deployment})</span>
        : <span className="text-fg-muted">No live model</span>),
    },
    {
      key: "draft", header: "Draft", sortValue: (o) => o.drafts.length,
      cell: (o) => (o.drafts.length === 0 ? <span className="text-fg-muted">No draft</span> : (
        <div className="flex flex-col gap-1 py-2">
          {o.drafts.map((d) => (
            <div key={`${d.kind}:${d.name}:${d.version}`} className="flex flex-wrap items-center gap-2">
              <span>{draftTitle(d)}</span>
              {isFromCode(d) ? (
                <StatusPill title={d.code_revision ? `Changed in code at ${d.code_revision}` : "Changed in code"}>From code</StatusPill>
              ) : null}
              <GatePill draft={d} />
            </div>
          ))}
        </div>
      )),
    },
  ];

  const search = (
    <Search data-page-search="" label="Search operations" value={query} onChange={setQuery}
      placeholder="Search operations" shortcut={["/"]} className={split ? "w-full" : "w-72"} />
  );
  const nothing = query ? (
    <EmptyState title="No operation matches" description={`Nothing matches "${query}".`}
      action={<Button onClick={() => setQuery("")}>Show all operations</Button>} />
  ) : (
    <EmptyState title="No operations" description="The registry holds no LLM operations yet. They are seeded when the backend starts." />
  );

  return (
    <div className="flex flex-col gap-6 p-6 lg:p-8">
      {/* Only the title until the user is known to be an admin: nothing
          about the screen's content is said to anyone else. */}
      <PageTitle title="Prompts & models"
        description={access.isAdmin
          ? "The prompt and model each LLM operation runs live, and the drafts waiting at the gate."
          : undefined} />
      {access.error ? <ErrorState title="Could not check your access" error={access.error} /> : null}
      {access.known && !access.isAdmin && !access.error ? (
        <EmptyState title="Prompts & models is for admins"
          description="Only an admin can see or change the prompts and models FDI runs. Ask an admin if you need a change."
          action={<Link href="/companies" className={buttonClass()}>Go to Companies</Link>} />
      ) : null}
      {access.isAdmin && !split ? (
        <DataTable caption="Operations" tableId="registry-operations" columns={columns} rows={shown}
          rowKey={(o) => o.operation} rowLabel={(o) => o.operation} selectedKey={selected}
          initialSort={{ key: "operation", direction: "ascending" }}
          loading={operations.isPending} error={operations.isError ? operations.error : undefined}
          onRetry={() => void operations.refetch()}
          onRowOpen={(o) => { if (confirmLeave()) router.push(operationHref(o.operation)); }}
          toolbar={search} empty={nothing} />
      ) : null}
      {access.isAdmin && split ? (
        <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[15rem_minmax(0,1fr)] xl:grid-cols-[17rem_minmax(0,1fr)]">
          <nav aria-label="Operations" className="flex min-w-0 flex-col gap-2">
            <Link href="/prompts" onClick={leaving}
              className="focus-ring inline-flex items-center gap-1 self-start rounded-sm text-xs font-medium text-fg-muted hover:text-fg">
              <ArrowLeft aria-hidden="true" className="size-3.5" />
              All operations
            </Link>
            {search}
            {operations.isError ? (
              <ErrorState compact title="Operations did not load" error={operations.error} onRetry={() => void operations.refetch()} />
            ) : null}
            {operations.isPending ? (
              <div aria-busy="true" className="flex flex-col gap-3 rounded-lg border border-line bg-surface-1 p-3">
                {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} width={i % 2 ? "60%" : "80%"} />)}
              </div>
            ) : null}
            {!operations.isPending && !operations.isError ? (
              shown.length === 0 ? <p className="m-0 px-1 text-sm text-fg-muted">No operation matches.</p> : (
                <ul className="m-0 flex list-none flex-col gap-0.5 rounded-lg border border-line bg-surface-1 p-1">
                  {shown.map((o) => {
                    const current = o.operation === selected;
                    return (
                      <li key={o.operation}>
                        <Link href={operationHref(o.operation)} aria-current={current ? "location" : undefined} onClick={leaving}
                          className={cn(
                            "transition-ui focus-ring flex flex-col gap-0.5 rounded-md px-2 py-1.5",
                            current ? "bg-accent-subtle" : "hover:bg-surface-2",
                          )}>
                          <span className={cn("truncate font-mono text-xs font-medium", current ? "text-accent" : "text-fg")}>{o.operation}</span>
                          <span className="flex items-center justify-between gap-2 text-xs text-fg-muted">
                            <span className="truncate">{o.model ? o.model.model : "No live model"}</span>
                            {o.drafts.length > 0 ? (
                              <span className="shrink-0">{o.drafts.length === 1 ? "1 draft" : `${o.drafts.length} drafts`}</span>
                            ) : null}
                          </span>
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              )
            ) : null}
          </nav>
          <div className="min-w-0">{children}</div>
        </div>
      ) : null}
    </div>
  );
}
