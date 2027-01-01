"use client";

/** The gate of each draft an operation holds (R6, spec 2026-12-02 secs
 *  5.4-5.6): its eval -- the cost estimate before anything is spent, the
 *  optional LLM judge (scores shown, never gating), progress while it runs,
 *  then the verdict, the drops, the regressed items (each linked to its
 *  Langfuse trace when there is one) and the scores side by side -- and
 *  approval.
 *
 *  Approve is offered only when the server's gate says the draft would pass
 *  (`gate.approvable`); otherwise the gate's problems say why. A failed eval
 *  is never overridden here (spec sec 5.5). A review-only operation has no
 *  eval: its draft is approved on the admin's review alone. Approving (or
 *  evaluating) while an editor on the page holds unsaved edits would act on
 *  the saved draft, not what is on screen, so both wait until the edits are
 *  saved or discarded.
 *
 *  In prod there is no drafting (spec sec 5.8): this panel is not shown. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import type { RegistryDraftSummary, RegistryEvalRun } from "@/lib/api/schema";
import {
  approveRegistryDraft,
  getRegistryEval,
  getRegistryEvalEstimate,
  getRegistryModel,
  listRegistryOperations,
  startRegistryEval,
} from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import {
  draftTitle,
  gateLabel,
  langfuseTraceUrl,
  registryEstimateKey,
  registryEvalKey,
  registryModelKey,
  registryOperationsKey,
  useRegistryAccess,
  useSessionGeneration,
  useUnsavedEdits,
} from "@/lib/llmRegistry";
import { useSendOnce } from "@/lib/sendOnce";
import { Button, EmptyState, ErrorState, Input, StatusPill, cn, type PillTone } from "@/components/ui";
import { rekeyWarning } from "./ModelDraft";
import { asRecord, asStrings, card, codeBox, list, refusal, soft, subhead, useRegistryRefresh, type Json } from "./shared";

/** How often a queued or running eval is read again. */
export const EVAL_POLL_MS = 5_000;
export const OVER_CAP = "The estimate is more than what is left of today's spend cap.";
const UNSAVED_APPROVE = "Save or discard your edits before approving.";
const UNSAVED_EVAL = "Save or discard your edits before running an eval.";
export const NOT_APPROVABLE = "Not approvable yet";
const JUDGE_LABEL = "Include LLM judge (scores shown only, never gates)";

const row = "flex flex-wrap items-center gap-2";

/** A gate state (lib/llmRegistry `gateLabel`) as a pill tone. */
export const GATE_TONE: Record<string, PillTone> = {
  running: "running", awaiting: "warning", failed: "negative", verified: "positive", neutral: "pending",
};

const inr = (n: number) => `INR ${n.toFixed(2)}`;
const isActive = (status: string | null | undefined) => status === "queued" || status === "running";

const asNumber = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** An item's traces: S1 keys them by item id; a FOG eval by issuer, the
 *  first part of its `<issuer>:<basis>:<statement>:<tag>` item ids. */
function tracesOf(scores: Json | null, item: string): { live: string | null; draft: string | null } {
  const all = asRecord(scores?.trace_ids);
  const hit = asRecord(all?.[item]) ?? asRecord(all?.[item.split(":")[0]]);
  const id = (v: unknown) => (typeof v === "string" && v !== "" ? v : null);
  return { live: id(hit?.live), draft: id(hit?.draft) };
}

const METRICS = [["accuracy", "Accuracy"], ["citation_validity", "Citation validity"], ["completion_rate", "Completion"]] as const;
const two = (n: number | null) => (n === null ? "—" : n.toFixed(2));

/** Per kind, each metric as live → draft. */
function ScoreTable({ scores }: { scores: Json | null }) {
  const live = asRecord(asRecord(scores?.live)?.per_kind);
  const draft = asRecord(asRecord(scores?.draft)?.per_kind);
  const kinds = [...new Set([...Object.keys(live ?? {}), ...Object.keys(draft ?? {})])].sort();
  if (kinds.length === 0) return null;
  return (
    <div className="overflow-auto rounded-md border border-line">
      <table className="w-full border-separate border-spacing-0 text-sm" aria-label="Scores, live → draft">
        <thead>
          <tr>
            <th scope="col" className="h-8 border-b border-line px-3 text-left text-xs font-medium text-fg-muted">Kind</th>
            {METRICS.map(([key, label]) => (
              <th key={key} scope="col" className="h-8 border-b border-line px-3 text-right text-xs font-medium text-fg-muted">{label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {kinds.map((kind) => (
            <tr key={kind} className="group/row">
              <td className="h-9 border-b border-line px-3 font-mono text-xs group-last/row:border-b-0">{kind}</td>
              {METRICS.map(([key]) => (
                <td key={key} className="tabular h-9 border-b border-line px-3 text-right group-last/row:border-b-0">
                  {`${two(asNumber(asRecord(live?.[kind])?.[key]))} → ${two(asNumber(asRecord(draft?.[kind])?.[key]))}`}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One eval run: progress while it runs, then the verdict, the drops, the
 *  regressed items (linked to Langfuse when it is on here and the item has
 *  a trace), the scores, and the optional judge's (never gating). */
export function EvalResult({ run, langfuseUrl }: { run: RegistryEvalRun; langfuseUrl: string | null }) {
  const verdict = asRecord(run.verdict);
  const scores = asRecord(run.scores);
  const drops = asStrings(verdict?.drops);
  const regressed = asStrings(verdict?.regressed_items);
  const progress = `${run.items_done}/${run.items_total} items`;
  const judge = scores?.judge;

  let mark;
  if (isActive(run.status)) {
    mark = <StatusPill tone="running">{run.status === "queued" ? "Queued" : "Running"}</StatusPill>;
  } else if (run.status === "passed") {
    mark = <StatusPill tone="positive">Passed: no regression against live</StatusPill>;
  } else if (verdict) {
    mark = <StatusPill tone="negative">Failed: regressed against live</StatusPill>;
  } else {
    mark = <StatusPill tone="negative">Failed: the eval did not finish</StatusPill>;
  }
  const active = isActive(run.status);
  const share = run.items_total > 0 ? Math.min(1, run.items_done / run.items_total) : 0;

  return (
    <div className="flex flex-col gap-3">
      <p className={cn(row, "m-0")} aria-live="polite">
        {mark}
        <span className={cn(soft, "tabular")}>{progress}</span>
        {run.include_judge ? <span className={soft}>with LLM judge</span> : null}
        {run.cost_inr != null ? <span className={cn(soft, "tabular")}>spent {inr(run.cost_inr)}</span> : null}
      </p>
      {active ? (
        <div role="progressbar" aria-label="Eval progress" aria-valuemin={0} aria-valuemax={run.items_total}
          aria-valuenow={run.items_done} className="h-1.5 w-full max-w-sm overflow-hidden rounded-full bg-surface-2">
          <div className="h-full rounded-full bg-accent transition-ui" style={{ width: `${share * 100}%` }} />
        </div>
      ) : null}
      {run.error ? <p role="alert" className={refusal}>{run.error}</p> : null}
      {drops.length > 0 ? (
        <div className="flex flex-col gap-1">
          <h4 className={subhead}>Drops</h4>
          <ul aria-label="Drops" className={list}>
            {drops.map((d) => <li key={d} className="font-mono text-xs leading-5">{d}</li>)}
          </ul>
        </div>
      ) : null}
      {regressed.length > 0 ? (
        <div className="flex flex-col gap-1">
          <h4 className={subhead}>Regressed items</h4>
          <ul aria-label="Regressed items" className={list}>
            {regressed.map((item) => {
              const traces = tracesOf(scores, item);
              const draftUrl = langfuseTraceUrl(langfuseUrl, traces.draft);
              const liveUrl = langfuseTraceUrl(langfuseUrl, traces.live);
              return (
                <li key={item} className="font-mono text-xs leading-5">
                  {draftUrl ? <a className={link} href={draftUrl} target="_blank" rel="noreferrer">{`${item} (draft trace)`}</a> : item}
                  {liveUrl ? <>, <a className={link} href={liveUrl} target="_blank" rel="noreferrer">live trace</a></> : null}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
      <ScoreTable scores={scores} />
      {judge != null ? (
        <details className="text-sm">
          <summary className="focus-ring cursor-pointer rounded-sm text-fg-muted hover:text-fg">LLM judge scores (shown only, never gates)</summary>
          <pre className={cn(codeBox, "mt-2 whitespace-pre-wrap wrap-anywhere")}>
            {JSON.stringify(judge, null, 2)}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

const link = "focus-ring rounded-sm text-accent underline-offset-2 hover:underline";

/** The selected operation's drafts, each with its eval and approval. */
export function EvalPanels({ operation, pollMs = EVAL_POLL_MS, emptyAction }: {
  operation: string; pollMs?: number;
  /** With it, an operation with no draft says so and offers this one action. */
  emptyAction?: ReactNode;
}) {
  const access = useRegistryAccess();
  const generation = useSessionGeneration();
  // Lives here: an approved draft leaves the list, and its panel with it.
  // Kept with its operation, so another operation does not show it.
  const [approved, setApproved] = useState<{ operation: string; text: string } | null>(null);
  const operations = useQuery({
    queryKey: registryOperationsKey(generation),
    queryFn: listRegistryOperations,
    enabled: access.isAdmin,
  });
  if (!access.isAdmin || !access.context || access.context.env === "prod") return null;
  const op = operations.data?.find((o) => o.operation === operation);
  if (!op) return null;
  return (
    <div className="flex flex-col gap-4">
      {approved?.operation === operation ? (
        <p role="status" className="m-0 flex items-center gap-2 text-sm font-medium text-fg">
          <StatusPill tone="positive">Live</StatusPill>
          {approved.text}
        </p>
      ) : null}
      {op.drafts.length === 0 && emptyAction ? (
        <EmptyState title="No draft to test"
          description="Save a prompt or model draft first. Its evaluation run and approval then show here."
          action={emptyAction} />
      ) : null}
      {op.drafts.map((d) => (
        <EvalPanel key={`${d.kind}:${d.name}:${d.version}`} operation={op.operation} draft={d}
          reviewOnly={op.review_only || !d.gate.eval_needed} langfuseUrl={access.context!.langfuse_url ?? null}
          pollMs={pollMs} onApproved={(text) => setApproved({ operation, text })} />
      ))}
    </div>
  );
}

function EvalPanel({ operation, draft, reviewOnly, langfuseUrl, pollMs, onApproved }: {
  operation: string; draft: RegistryDraftSummary; reviewOnly: boolean; langfuseUrl: string | null;
  pollMs: number; onApproved: (notice: string) => void;
}) {
  const generation = useSessionGeneration();
  const client = useQueryClient();
  const unsaved = useUnsavedEdits();
  const id = useId();
  const [includeJudge, setIncludeJudge] = useState(false);
  // The eval this panel started, and the gate's latest eval when it did:
  // shown only until the gate's refetch names it (or a newer one).
  const [started, setStarted] = useState<{ id: string; before: string | null } | null>(null);
  const [note, setNote] = useState("");
  const gate = draft.gate;
  const kindWord = draft.kind === "model" ? "Model" : "Prompt";

  const refresh = useRegistryRefresh();
  const refreshOnConflict = async (error: unknown) => {
    if (error instanceof ApiError && error.status === 409) await refresh();
  };

  const estimate = useQuery({
    queryKey: registryEstimateKey(generation, draft, includeJudge),
    queryFn: () => getRegistryEvalEstimate(draft.kind, draft.name, includeJudge),
    enabled: !reviewOnly,
  });
  // The gate's latest eval, so a newer one (another admin's) shows; the
  // one just started only until the gate's refetch lands.
  const evalId = started !== null && gate.latest_eval_id === started.before
    ? started.id : (gate.latest_eval_id ?? started?.id ?? null);
  const evalRun = useQuery({
    queryKey: registryEvalKey(generation, evalId ?? ""),
    queryFn: () => getRegistryEval(evalId!),
    enabled: !reviewOnly && evalId !== null,
    refetchInterval: (q) => (isActive(q.state.data?.status) ? pollMs : false),
  });
  // A run seen going that has now finished moved the gate: read it again.
  const status = evalRun.data?.status;
  const watched = useRef(false);
  useEffect(() => {
    if (isActive(status)) watched.current = true;
    else if (status && watched.current) {
      watched.current = false;
      // The gate moved, and so did what is left of today's cap.
      void client.invalidateQueries({ queryKey: registryOperationsKey(generation) });
      void client.invalidateQueries({ queryKey: registryEstimateKey(generation) });
    }
  }, [status, client, generation]);

  // Approving a model draft that re-keys a stage: say what the next run pays for.
  const model = useQuery({
    queryKey: registryModelKey(generation, operation),
    queryFn: () => getRegistryModel(operation),
    enabled: draft.kind === "model",
  });
  const rekey = draft.kind === "model" && model.data?.draft
    ? rekeyWarning(operation, model.data.live, model.data.draft) : null;

  const sendOnce = useSendOnce();
  const start = useMutation({
    // After another eval, or once the draft was saved again, it is a new action.
    mutationFn: () => sendOnce([draft.kind, draft.name, draft.version, draft.updated_at, includeJudge, gate.latest_eval_id],
      (key) => startRegistryEval(draft.kind, draft.name, includeJudge, key)),
    onSuccess: async (accepted) => {
      // Watched from the start: even a run that is over by its first read
      // moves the gate.
      watched.current = true;
      setStarted({ id: accepted.eval_id, before: gate.latest_eval_id });
      await refresh();
    },
    onError: refreshOnConflict,
  });
  const approve = useMutation({
    mutationFn: () => approveRegistryDraft(draft.kind, draft.name, note.trim() || null),
    onSuccess: async (change) => {
      onApproved(`${kindWord} ${change.name} v${change.version} is live`);
      await refresh();
    },
    onError: refreshOnConflict,
  });

  const e = estimate.data;
  const overCap = e !== undefined && e.remaining_cap_inr !== null && e.estimate_inr > e.remaining_cap_inr;
  const running = isActive(evalRun.data?.status) || isActive(gate.latest_eval_status);
  const canRun = e !== undefined && !overCap && !running && !unsaved;
  const label = gateLabel(draft);
  const problemsId = `${id}-problems`;

  return (
    <section aria-label={`Gate for ${draftTitle(draft).toLowerCase()} (${draft.name})`} className={card}>
      <header className={row}>
        <h2 className="m-0 text-base font-semibold text-fg">
          {draftTitle(draft)} <span className="font-mono text-sm font-normal text-fg-muted">{draft.name}</span>
        </h2>
        <StatusPill tone={GATE_TONE[label.state]}>{label.label}</StatusPill>
        {reviewOnly ? <StatusPill title="No eval gates this operation; the admin's review does">Review only</StatusPill> : null}
      </header>

      {reviewOnly ? (
        <p className={cn(soft, "m-0")}>No eval covers {operation}: approving it rests on your review of the draft.</p>
      ) : (
        <div className="flex flex-col gap-3">
          <div>
            <h3 className="m-0 text-sm font-semibold text-fg">Evaluation run</h3>
            <p className={cn(soft, "m-0")}>Runs the saved draft over the evaluation set and compares it with live.</p>
          </div>
          <p className={cn(row, "m-0 text-sm")}>
            {e ? (
              <>
                <span className="tabular text-fg">
                  {`≈ ${inr(e.estimate_inr)}; remaining today${e.remaining_cap_inr === null ? ": no cap" : ` ${inr(e.remaining_cap_inr)}`}`}
                </span>
                <span className={cn(soft, "tabular")}>{e.items} items{e.estimate_inr === 0 ? ", no recent runs to estimate from" : ""}</span>
              </>
            ) : estimate.isError ? (
              <span role="alert" className="text-negative">{(estimate.error as Error).message}</span>
            ) : <span className={soft}>Estimating the cost…</span>}
          </p>
          <label className={cn(row, "text-sm text-fg")}>
            <input type="checkbox" className="size-4 accent-(--accent)" checked={includeJudge} onChange={(ev) => setIncludeJudge(ev.target.checked)} />
            {JUDGE_LABEL}
          </label>
          <div className={row}>
            <Button variant={gate.approvable ? "secondary" : "primary"} disabled={!canRun} busy={start.isPending} busyLabel="Starting"
              onClick={() => start.mutate()}>
              Run eval
            </Button>
            {overCap ? <span className={soft}>{OVER_CAP}</span> : null}
            {unsaved && !overCap ? <span className={soft}>{UNSAVED_EVAL}</span> : null}
          </div>
          {start.isError ? <p role="alert" className={refusal}>{(start.error as Error).message}</p> : null}
          {evalRun.data ? (
            <div className="rounded-md border border-line bg-surface-2 p-3">
              <EvalResult run={evalRun.data} langfuseUrl={langfuseUrl} />
            </div>
          ) : null}
          {evalRun.isError ? <ErrorState compact title="The eval did not load" error={evalRun.error} onRetry={() => void evalRun.refetch()} /> : null}
        </div>
      )}

      <div className="flex flex-col gap-3 border-t border-line pt-4">
        <h3 className="m-0 text-sm font-semibold text-fg">Approve</h3>
        {!gate.approvable ? (
          <ul id={problemsId} aria-label="Why it cannot be approved yet" className={list}>
            {(gate.problems.length > 0 ? gate.problems : [NOT_APPROVABLE]).map((p) => <li key={p}>{p}</li>)}
          </ul>
        ) : null}
        {rekey ? (
          <p className="m-0 rounded-md border border-warning-line bg-warning-subtle px-3 py-2 text-sm text-fg">
            <strong className="font-semibold">Note:</strong> {rekey}
          </p>
        ) : null}
        <div className="flex flex-wrap items-end gap-2">
          <div className="w-80">
            <Input label="Approval note" value={note} maxLength={2000} onChange={(ev) => setNote(ev.target.value)} />
          </div>
          <Button variant={gate.approvable ? "primary" : "secondary"} disabled={!gate.approvable || unsaved || running} busy={approve.isPending} busyLabel="Approving"
            aria-describedby={!gate.approvable ? problemsId : undefined}
            onClick={() => approve.mutate()}>
            Approve
          </Button>
          {unsaved ? <span className={soft}>{UNSAVED_APPROVE}</span> : null}
        </div>
        {approve.isError ? <p role="alert" className={refusal}>{(approve.error as Error).message}</p> : null}
      </div>
    </section>
  );
}
