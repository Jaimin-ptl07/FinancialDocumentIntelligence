"use client";

/** `/prompts` (R6, spec 2026-12-02 sec 5.6): every LLM Operation in one
 *  table -- its live prompt(s), its live model and deployment, and each
 *  pending draft with where it stands at the gate. Admins only: anyone else
 *  is told so, and the operations are never asked for.
 *
 *  Choosing an operation selects it in the address (`/prompts?op=<name>`),
 *  so the panels below the list (draft editor, model, eval, history) can
 *  open on it and a reload keeps it. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import type { RegistryOperation } from "@/lib/api/schema";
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
import { PageHeader } from "@/components/shell/PageHeader";
import { Badge, EmptyState, StatusMark, Table, type Column } from "@/components/ui";

const note = { display: "block", fontSize: "var(--text-xs)", color: "var(--ink-soft)" } as const;

export const operationHref = (operation: string) => `/prompts?op=${encodeURIComponent(operation)}`;

export function OperationList({ selected = null }: { selected?: string | null }) {
  const access = useRegistryAccess();
  const generation = useSessionGeneration();
  const operations = useQuery({
    queryKey: registryOperationsKey(generation),
    queryFn: listRegistryOperations,
    enabled: access.isAdmin,
  });
  const list = operations.data ?? [];
  const shared = sharedPrompts(list);

  const columns: Column<RegistryOperation>[] = [
    {
      key: "operation", header: "Operation", sortValue: (o) => o.operation,
      cell: (o) => (
        <div>
          <Link href={operationHref(o.operation)} aria-current={o.operation === selected ? "location" : undefined}
            onClick={(e) => { if (!confirmLeave()) e.preventDefault(); }}
            className="data" style={{ fontWeight: o.operation === selected ? "var(--weight-bold)" : "var(--weight-semibold)" }}>
            {o.operation}
          </Link>{" "}
          {o.review_only ? <Badge title="No eval gates this operation; the admin's review does">Review only</Badge> : null}
        </div>
      ),
    },
    {
      key: "prompt", header: "Live prompt",
      cell: (o) => (o.prompts.length === 0 ? "—" : (
        <div>
          {o.prompts.map((p) => (
            <div key={p.name}>
              <span className="data">{p.name} v{p.version}</span>
              {shared.get(o.operation)?.get(p.name) ? (
                <span style={note}>Shared with {shared.get(o.operation)!.get(p.name)!.join(", ")}</span>
              ) : null}
            </div>
          ))}
        </div>
      )),
    },
    {
      key: "model", header: "Model (deployment)", sortValue: (o) => o.model?.model,
      cell: (o) => (o.model
        ? <span className="data">{o.model.model} ({o.model.deployment})</span>
        : <span style={{ color: "var(--ink-soft)" }}>No live model</span>),
    },
    {
      key: "draft", header: "Draft",
      cell: (o) => (o.drafts.length === 0 ? <span style={{ color: "var(--ink-soft)" }}>No draft</span> : (
        <div style={{ display: "grid", gap: "var(--sp-1)" }}>
          {o.drafts.map((d) => {
            const gate = gateLabel(d);
            return (
              <div key={`${d.kind}:${d.name}:${d.version}`}>
                {draftTitle(d)}{" "}
                {isFromCode(d) ? (
                  <Badge title={d.code_revision ? `Changed in code at ${d.code_revision}` : "Changed in code"}>From code</Badge>
                ) : null}{" "}
                <StatusMark state={gate.state} label={gate.label}
                  title={d.gate.problems.length > 0 ? d.gate.problems.join("; ") : undefined} />
              </div>
            );
          })}
        </div>
      )),
    },
  ];

  return (
    <>
      {/* Only the title until the user is known to be an admin: nothing
          about the screen's content is said to anyone else. */}
      {access.isAdmin ? (
        <PageHeader eyebrow="Admin" title="Prompts & models"
          lede="The prompt and model each LLM operation runs live, and the drafts waiting at the gate." />
      ) : <PageHeader title="Prompts & models" />}
      <div style={{ padding: "var(--sp-6) var(--sp-8)", maxWidth: "80rem" }}>
        {access.error ? <p role="alert" className="field-error">{(access.error as Error).message}</p> : null}
        {access.known && !access.isAdmin && !access.error ? (
          <EmptyState title="Prompts & models is for admins"
            description="Only an admin can see or change the prompts and models FDI runs." />
        ) : null}
        {access.isAdmin ? (
          <>
            {operations.isError ? <p role="alert" className="field-error">{(operations.error as Error).message}</p> : null}
            <Table caption="Operations" columns={columns} rows={list} rowKey={(o) => o.operation}
              loading={operations.isPending} empty="No operations." />
          </>
        ) : null}
      </div>
    </>
  );
}
