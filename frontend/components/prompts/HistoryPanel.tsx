"use client";

/** Version history (R6, spec 2026-12-02 secs 5.5, 5.6 and 5.8): one panel
 *  per prompt the operation runs (a shared prompt's too) and one for its
 *  model config. Each version shows its status, where it came from, who
 *  approved it and when, its note, its eval (opened in place) and, for a
 *  version promoted from local, the eval evidence it carried.
 *
 *  A retired version can be made live again: rollback needs no eval (it was
 *  live before), asks first, and is allowed in prod too -- that is prod's
 *  only change on this screen. */

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import type { RegistryModelConfig, RegistryPromptVersion } from "@/lib/api/schema";
import {
  getRegistryEval,
  getRegistryModel,
  getRegistryPrompt,
  listRegistryOperations,
  rollbackRegistryVersion,
} from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import { formatDay } from "@/lib/format";
import {
  promptNames,
  registryEvalKey,
  registryModelKey,
  registryOperationsKey,
  registryPromptKey,
  useRegistryAccess,
  useSessionGeneration,
} from "@/lib/llmRegistry";
import { Button, Table, type Column } from "@/components/ui";
import { EvalResult } from "./EvalPanel";
import { rekeyWarning } from "./ModelDraft";
import { asRecord, asStrings, list, soft, useRegistryRefresh, type Json } from "./shared";

type Kind = "prompt" | "model";
type HistoryRow = RegistryPromptVersion | RegistryModelConfig;
interface HistoryDetail { history: HistoryRow[]; live: HistoryRow | null }


const STATUS: Record<string, string> = { live: "Live", draft: "Draft", retired: "Retired", discarded: "Discarded" };
/** Live in weight, a discarded version struck through and faded: told apart
 *  by more than colour. */
const statusStyle = (status: string): React.CSSProperties =>
  status === "live" ? { fontWeight: "var(--weight-semibold)" }
    : status === "discarded" ? { textDecoration: "line-through", color: "var(--ink-soft)" }
      : {};


/** A row's eval, read only when the admin opens it. */
function EvalLink({ id, langfuseUrl }: { id: string; langfuseUrl: string | null }) {
  const generation = useSessionGeneration();
  const [open, setOpen] = useState(false);
  const run = useQuery({
    queryKey: registryEvalKey(generation, id),
    queryFn: () => getRegistryEval(id),
    enabled: open,
  });
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="data" style={{ cursor: "pointer" }}>{`Eval ${id.slice(0, 8)}`}</summary>
      {run.data ? <EvalResult run={run.data} langfuseUrl={langfuseUrl} />
        : run.isError ? <p role="alert" className="field-error">{(run.error as Error).message}</p>
          : open ? <p style={soft}>Loading the eval…</p> : null}
    </details>
  );
}

/** The eval evidence a promoted version carried (export bundle `eval`:
 *  id, verdict, scores, versions), in one line, expandable. */
function Evidence({ evidence }: { evidence: Json }) {
  const verdict = asRecord(evidence.verdict);
  const drops = asStrings(verdict?.drops);
  const regressed = asStrings(verdict?.regressed_items);
  const outcome = verdict === null ? "no verdict" : verdict.passed === true ? "eval passed" : "eval failed";
  const summary = `Promoted: ${outcome} · ${drops.length} drops · ${regressed.length} regressed`;
  return (
    <details>
      <summary style={{ cursor: "pointer" }}>{summary}</summary>
      <div style={{ display: "grid", gap: "var(--sp-1)", paddingTop: "var(--sp-1)" }}>
        {typeof evidence.id === "string" ? <span style={soft}>Eval <span className="data">{evidence.id}</span></span> : null}
        {drops.length > 0 ? <ul aria-label="Drops" style={list}>{drops.map((d) => <li key={d} className="data">{d}</li>)}</ul> : null}
        {regressed.length > 0 ? (
          <ul aria-label="Regressed items" style={list}>{regressed.map((r) => <li key={r} className="data">{r}</li>)}</ul>
        ) : null}
        {evidence.versions != null ? (
          <pre className="data" style={{ margin: 0, fontSize: "var(--text-xs)", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
            {JSON.stringify(evidence.versions, null, 2)}
          </pre>
        ) : null}
      </div>
    </details>
  );
}

/** One prompt's (or the operation's model config's) versions. */
export function HistoryPanel({ kind, name }: { kind: Kind; name: string }) {
  const generation = useSessionGeneration();
  const access = useRegistryAccess();
  const refresh = useRegistryRefresh();
  const [confirming, setConfirming] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const detail = useQuery({
    queryKey: kind === "prompt" ? registryPromptKey(generation, name) : registryModelKey(generation, name),
    // The editors' own queries (same keys), read here for their history.
    queryFn: async (): Promise<HistoryDetail> =>
      kind === "prompt" ? await getRegistryPrompt(name) : await getRegistryModel(name),
    enabled: access.isAdmin,
  });

  const rollback = useMutation({
    mutationFn: (version: number) => rollbackRegistryVersion(kind, name, version),
    onSuccess: async (change) => {
      setConfirming(null);
      setNotice(`v${change.version} is live now`);
      await refresh();
    },
    onError: async (error) => {
      if (error instanceof ApiError && error.status === 409) await refresh();
    },
  });

  const title = kind === "prompt" ? `History of prompt ${name}` : `History of the ${name} model config`;
  if (!access.isAdmin) return null;
  if (detail.isError) {
    // An operation without a model config is not an error worth showing.
    if (detail.error instanceof ApiError && detail.error.status === 404) return null;
    return <p role="alert" className="field-error">{(detail.error as Error).message}</p>;
  }
  if (!detail.data) return <p style={soft}>Loading the history…</p>;
  const { history, live } = detail.data;
  const langfuseUrl = access.context?.langfuse_url ?? null;

  const columns: Column<HistoryRow>[] = [
    {
      key: "version", header: "Version",
      cell: (r) => (
        <span>
          <span className="data">v{r.version}</span>
          {"deployment" in r ? <span style={{ ...soft, display: "block" }} className="data">{`${r.model} (${r.deployment})`}</span> : null}
        </span>
      ),
    },
    {
      key: "status", header: "Status",
      cell: (r) => <span data-status={r.status} style={statusStyle(r.status)}>{STATUS[r.status] ?? r.status}</span>,
    },
    { key: "origin", header: "Origin", cell: (r) => r.origin },
    {
      key: "approver", header: "Approved by",
      cell: (r) => r.approved_by_email ?? (
        <span style={soft} title={r.created_by_email ? `Created by ${r.created_by_email}` : undefined}>—</span>
      ),
    },
    { key: "date", header: "Date", cell: (r) => formatDay(r.approved_at ?? r.created_at) },
    { key: "note", header: "Note", cell: (r) => r.note ?? <span style={soft}>—</span> },
    {
      key: "eval", header: "Eval",
      cell: (r) => (r.eval_run_id ? <EvalLink id={r.eval_run_id} langfuseUrl={langfuseUrl} />
        : asRecord(r.promotion_evidence) ? <Evidence evidence={asRecord(r.promotion_evidence)!} />
          : <span style={soft}>—</span>),
    },
    {
      key: "action", header: <span className="sr-only">Actions</span>,
      cell: (r) => {
        if (r.status !== "retired") return null;
        if (confirming === r.version) {
          // A model config whose stage keys on it: what the next run pays
          // for again, as Approve says it (ModelDraft `rekeyWarning`).
          const rekey = kind === "model" && "deployment" in r && live && "deployment" in live
            ? rekeyWarning(name, live, r) : null;
          return (
            <div style={{ display: "grid", gap: "var(--sp-1)" }}>
              <span style={soft}>{`Make v${r.version} live again?${live ? ` v${live.version} is retired.` : ""}`}</span>
              {rekey ? <span style={{ fontSize: "var(--text-sm)" }}><strong>Note:</strong> {rekey}</span> : null}
              <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--sp-1)" }}>
                <Button size="sm" variant="primary" busy={rollback.isPending} busyLabel="Rolling back"
                  aria-label={`Confirm roll back ${name} to v${r.version}`} onClick={() => rollback.mutate(r.version)}>
                  {`Confirm roll back to v${r.version}`}
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setConfirming(null)}>Cancel</Button>
              </div>
            </div>
          );
        }
        return (
          <Button size="sm" aria-label={`Roll back ${name} to v${r.version}`}
            onClick={() => { setConfirming(r.version); setNotice(null); rollback.reset(); }}>
            {`Roll back to v${r.version}`}
          </Button>
        );
      },
    },
  ];

  return (
    <section aria-label={title} style={{ display: "grid", gap: "var(--sp-2)" }}>
      <h3 className="eyebrow" style={{ margin: 0 }}>
        {kind === "prompt" ? <>History · <span className="data">{name}</span></> : "History · model config"}
      </h3>
      {notice ? <p role="status" style={{ margin: 0, fontWeight: "var(--weight-semibold)" }}>{notice}</p> : null}
      {rollback.isError ? <p role="alert" className="field-error" style={{ margin: 0 }}>{(rollback.error as Error).message}</p> : null}
      <Table<HistoryRow> columns={columns} rows={history} rowKey={(r) => r.id} caption={title}
        empty="No versions yet." />
    </section>
  );
}

/** The selected operation's histories: each prompt it runs, then its model. */
export function HistoryPanels({ operation }: { operation: string }) {
  const access = useRegistryAccess();
  const generation = useSessionGeneration();
  const operations = useQuery({
    queryKey: registryOperationsKey(generation),
    queryFn: listRegistryOperations,
    enabled: access.isAdmin,
  });
  const op = operations.data?.find((o) => o.operation === operation);
  if (!access.isAdmin || !op) return null;
  const hasModel = op.model !== null || op.drafts.some((d) => d.kind === "model");
  return (
    <div style={{ display: "grid", gap: "var(--sp-6)" }}>
      <h2 style={{ margin: 0, fontSize: "var(--text-md)" }}>History</h2>
      {promptNames(op).map((name) => <HistoryPanel key={name} kind="prompt" name={name} />)}
      {/* Keyed by operation, so an open rollback confirmation never follows
          a switch to another operation, wherever this is mounted. */}
      {hasModel ? <HistoryPanel key={`model:${operation}`} kind="model" name={operation} /> : null}
    </div>
  );
}
