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
  getRegistryPromptVersion,
  listRegistryOperations,
  rollbackRegistryVersion,
} from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import { formatDateTime, formatDay, formatRelative } from "@/lib/format";
import {
  promptNames,
  registryEvalKey,
  registryModelKey,
  registryOperationsKey,
  registryPromptKey,
  useRegistryAccess,
  useSessionGeneration,
} from "@/lib/llmRegistry";
import { Button, DataTable, ErrorState, Sheet, SkeletonText, StatusPill, cn, type DataColumn, type PillTone } from "@/components/ui";
import { EvalResult } from "./EvalPanel";
import { rekeyWarning } from "./ModelDraft";
import { asRecord, asStrings, codeBox, list, refusal, soft, useRegistryRefresh, type Json } from "./shared";

type Kind = "prompt" | "model";
type HistoryRow = RegistryPromptVersion | RegistryModelConfig;
interface HistoryDetail { history: HistoryRow[]; live: HistoryRow | null }


const STATUS: Record<string, string> = { live: "Live", draft: "Draft", retired: "Retired", discarded: "Discarded" };
const STATUS_TONE: Record<string, PillTone> = { live: "positive", draft: "info", retired: "neutral", discarded: "neutral" };
const none = <span className="text-fg-subtle">—</span>;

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
    <details className="py-1" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="focus-ring cursor-pointer whitespace-nowrap rounded-sm font-mono text-xs text-accent">{`Eval ${id.slice(0, 8)}`}</summary>
      <div className="pt-2">
        {run.data ? <EvalResult run={run.data} langfuseUrl={langfuseUrl} />
          : run.isError ? <p role="alert" className={refusal}>{(run.error as Error).message}</p>
            : open ? <SkeletonText lines={2} /> : null}
      </div>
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
    <details className="py-1">
      <summary className="focus-ring cursor-pointer rounded-sm text-fg-muted hover:text-fg">{summary}</summary>
      <div className="flex flex-col gap-1 pt-2">
        {typeof evidence.id === "string" ? <span className={soft}>Eval <span className="font-mono text-xs">{evidence.id}</span></span> : null}
        {drops.length > 0 ? (
          <ul aria-label="Drops" className={list}>{drops.map((d) => <li key={d} className="font-mono text-xs leading-5">{d}</li>)}</ul>
        ) : null}
        {regressed.length > 0 ? (
          <ul aria-label="Regressed items" className={list}>{regressed.map((r) => <li key={r} className="font-mono text-xs leading-5">{r}</li>)}</ul>
        ) : null}
        {evidence.versions != null ? (
          <pre className={cn(codeBox, "whitespace-pre-wrap wrap-anywhere")}>
            {JSON.stringify(evidence.versions, null, 2)}
          </pre>
        ) : null}
      </div>
    </details>
  );
}

/** One stored prompt version's text, read when the admin asks to see it. */
function VersionText({ name, version, onClose }: { name: string; version: number | null; onClose: () => void }) {
  const generation = useSessionGeneration();
  const row = useQuery({
    queryKey: [...registryPromptKey(generation, name), "version", version],
    queryFn: () => getRegistryPromptVersion(name, version!),
    enabled: version !== null,
  });
  return (
    <Sheet open={version !== null} onClose={onClose} size="lg" title={`${name} v${version ?? ""}`}
      description={row.data ? `${STATUS[row.data.status] ?? row.data.status}, ${formatDateTime(row.data.approved_at ?? row.data.created_at)}` : undefined}>
      {row.isError ? <ErrorState title="This version did not load" error={row.error} onRetry={() => void row.refetch()} />
        : row.data ? (
          <pre role="region" aria-label={`${name} v${row.data.version} text`} tabIndex={0}
            className={cn(codeBox, "max-h-none whitespace-pre-wrap wrap-anywhere")}>{row.data.text ?? ""}</pre>
        ) : <SkeletonText lines={8} />}
    </Sheet>
  );
}

/** One prompt's (or the operation's model config's) versions. */
export function HistoryPanel({ kind, name }: { kind: Kind; name: string }) {
  const generation = useSessionGeneration();
  const access = useRegistryAccess();
  const refresh = useRegistryRefresh();
  const [confirming, setConfirming] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [viewing, setViewing] = useState<number | null>(null);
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
    return <ErrorState title={`${title} did not load`} error={detail.error} onRetry={() => void detail.refetch()} />;
  }
  if (!detail.data) {
    return (
      <div aria-busy="true" className="flex flex-col gap-2 rounded-lg border border-line bg-surface-1 p-4">
        <span className="sr-only">Loading the history</span>
        <SkeletonText lines={4} />
      </div>
    );
  }
  const { history, live } = detail.data;
  const langfuseUrl = access.context?.langfuse_url ?? null;

  const columns: DataColumn<HistoryRow>[] = [
    {
      key: "version", header: "Version", pinned: true,
      cell: (r) => (
        <span className="block py-1">
          <span className="tabular font-medium text-fg">v{r.version}</span>
          <span className="block text-xs text-fg-muted">{r.origin}</span>
          {"deployment" in r ? <span className="block whitespace-nowrap font-mono text-xs text-fg-muted">{`${r.model} (${r.deployment})`}</span> : null}
        </span>
      ),
    },
    {
      key: "status", header: "Status", pinned: true,
      cell: (r) => (
        <StatusPill tone={STATUS_TONE[r.status] ?? "neutral"} className={r.status === "discarded" ? "line-through" : undefined}>
          <span data-status={r.status}>{STATUS[r.status] ?? r.status}</span>
        </StatusPill>
      ),
    },
    {
      key: "approver", header: "Approved", pinned: true,
      cell: (r) => {
        const at = r.approved_at ?? r.created_at;
        return (
          <span className="block py-1">
            <span className="block">
              {r.approved_by_email ?? (
                r.created_by_email
                  ? <span className="text-fg-muted" title={`Created by ${r.created_by_email}`}>{`Created by ${r.created_by_email}`}</span>
                  : <span className="text-fg-muted">Not approved</span>
              )}
            </span>
            <time dateTime={at} title={formatDateTime(at)} className="block whitespace-nowrap text-xs text-fg-muted">
              {`${formatDay(at)}, ${formatRelative(at)}`}
            </time>
          </span>
        );
      },
    },
    { key: "note", header: "Note", pinned: true, cell: (r) => (r.note ? <span className="block min-w-40 py-1">{r.note}</span> : none) },
    {
      key: "eval", header: "Eval", pinned: true,
      cell: (r) => (r.eval_run_id ? <EvalLink id={r.eval_run_id} langfuseUrl={langfuseUrl} />
        : asRecord(r.promotion_evidence) ? <Evidence evidence={asRecord(r.promotion_evidence)!} />
          : none),
    },
    {
      key: "action", header: "", pinned: true,
      cell: (r) => {
        const view = kind === "prompt" ? (
          <Button size="sm" variant="ghost" aria-label={`View ${name} v${r.version} text`} onClick={() => setViewing(r.version)}>
            View text
          </Button>
        ) : null;
        if (r.status !== "retired") return view ? <div className="flex justify-end">{view}</div> : null;
        if (confirming === r.version) {
          // A model config whose stage keys on it: what the next run pays
          // for again, as Approve says it (ModelDraft `rekeyWarning`).
          const rekey = kind === "model" && "deployment" in r && live && "deployment" in live
            ? rekeyWarning(name, live, r) : null;
          return (
            <div className="flex max-w-xs flex-col gap-1 py-2">
              <span className={soft}>{`Make v${r.version} live again?${live ? ` v${live.version} is retired.` : ""}`}</span>
              {rekey ? <span className="text-sm text-fg"><strong className="font-semibold">Note:</strong> {rekey}</span> : null}
              <div className="flex flex-wrap gap-1">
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
          <div className="flex justify-end gap-1 whitespace-nowrap">
            {view}
            <Button size="sm" aria-label={`Roll back ${name} to v${r.version}`}
              onClick={() => { setConfirming(r.version); setNotice(null); rollback.reset(); }}>
              {`Roll back to v${r.version}`}
            </Button>
          </div>
        );
      },
    },
  ];

  return (
    <section aria-label={title} className="flex min-w-0 flex-col gap-2">
      <h3 className="m-0 text-sm font-semibold text-fg">
        {kind === "prompt" ? <>Prompt <span className="font-mono font-medium">{name}</span></> : "Model configuration"}
      </h3>
      {notice ? (
        <p role="status" className="m-0 flex items-center gap-2 text-sm font-medium text-fg">
          <StatusPill tone="positive">Live</StatusPill>
          {notice}
        </p>
      ) : null}
      {rollback.isError ? <p role="alert" className={refusal}>{(rollback.error as Error).message}</p> : null}
      <DataTable<HistoryRow> columns={columns} rows={history} rowKey={(r) => r.id} caption={title}
        empty={<p className={cn(soft, "m-0 rounded-lg border border-dashed border-line p-4")}>No versions yet.</p>} />
      {kind === "prompt" ? <VersionText name={name} version={viewing} onClose={() => setViewing(null)} /> : null}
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
    <div className="flex flex-col gap-6">
      <h2 className="sr-only">History</h2>
      {promptNames(op).map((name) => <HistoryPanel key={name} kind="prompt" name={name} />)}
      {/* Keyed by operation, so an open rollback confirmation never follows
          a switch to another operation, wherever this is mounted. */}
      {hasModel ? <HistoryPanel key={`model:${operation}`} kind="model" name={operation} /> : null}
    </div>
  );
}
