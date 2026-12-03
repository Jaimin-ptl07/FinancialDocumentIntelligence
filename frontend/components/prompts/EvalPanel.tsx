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
import { useEffect, useId, useRef, useState } from "react";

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
  registryPromptKey,
  useRegistryAccess,
  useSessionGeneration,
  useUnsavedEdits,
} from "@/lib/llmRegistry";
import { Badge, Button, Input, StatusMark } from "@/components/ui";
import { rekeyWarning } from "./ModelDraft";

/** How often a queued or running eval is read again. */
export const EVAL_POLL_MS = 5_000;
export const OVER_CAP = "The estimate is more than what is left of today's spend cap.";
const UNSAVED_APPROVE = "Save or discard your edits before approving.";
const UNSAVED_EVAL = "Save or discard your edits before running an eval.";
const JUDGE_LABEL = "Include LLM judge (scores shown only, never gates)";

const soft = { fontSize: "var(--text-sm)", color: "var(--ink-soft)" } as const;
const row = { display: "flex", flexWrap: "wrap", gap: "var(--sp-2)", alignItems: "center" } as const;
const list = { margin: 0, paddingLeft: "var(--sp-5)", fontSize: "var(--text-sm)" } as const;

const inr = (n: number) => `INR ${n.toFixed(2)}`;
const isActive = (status: string | null | undefined) => status === "queued" || status === "running";

// The eval run's `verdict` and `scores` are JSON the eval job writes
// (pipeline/llm_eval `_finish`); every reader treats a missing key as absent.
type Json = Record<string, unknown>;
const asRecord = (v: unknown): Json | null => (v && typeof v === "object" && !Array.isArray(v) ? (v as Json) : null);
const asStrings = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : []);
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
    <div className="table-scroll">
      <table className="ledger-table" aria-label="Scores, live → draft">
        <thead>
          <tr>
            <th scope="col">Kind</th>
            {METRICS.map(([key, label]) => <th key={key} scope="col" className="num">{label}</th>)}
          </tr>
        </thead>
        <tbody>
          {kinds.map((kind) => (
            <tr key={kind}>
              <td className="data">{kind}</td>
              {METRICS.map(([key]) => (
                <td key={key} className="num data">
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
    mark = <StatusMark state="running" label={run.status === "queued" ? "Queued" : "Running"} />;
  } else if (run.status === "passed") {
    mark = <StatusMark state="verified" label="Passed: no regression against live" />;
  } else if (verdict) {
    mark = <StatusMark state="failed" label="Failed: regressed against live" />;
  } else {
    mark = <StatusMark state="failed" label="Failed: the eval did not finish" />;
  }

  return (
    <div style={{ display: "grid", gap: "var(--sp-2)" }}>
      <p style={{ ...row, margin: 0 }} aria-live="polite">
        {mark}
        <span style={soft}>{progress}</span>
        {run.include_judge ? <span style={soft}>· with LLM judge</span> : null}
        {run.cost_inr != null ? <span style={soft}>· spent {inr(run.cost_inr)}</span> : null}
      </p>
      {run.error ? <p role="alert" className="field-error" style={{ margin: 0 }}>{run.error}</p> : null}
      {drops.length > 0 ? (
        <div>
          <h4 className="eyebrow" style={{ margin: "0 0 var(--sp-1)" }}>Drops</h4>
          <ul aria-label="Drops" style={list}>
            {drops.map((d) => <li key={d} className="data">{d}</li>)}
          </ul>
        </div>
      ) : null}
      {regressed.length > 0 ? (
        <div>
          <h4 className="eyebrow" style={{ margin: "0 0 var(--sp-1)" }}>Regressed items</h4>
          <ul aria-label="Regressed items" style={list}>
            {regressed.map((item) => {
              const traces = tracesOf(scores, item);
              const draftUrl = langfuseTraceUrl(langfuseUrl, traces.draft);
              const liveUrl = langfuseTraceUrl(langfuseUrl, traces.live);
              return (
                <li key={item} className="data">
                  {draftUrl ? <a href={draftUrl} target="_blank" rel="noreferrer">{`${item} (draft trace)`}</a> : item}
                  {liveUrl ? <> · <a href={liveUrl} target="_blank" rel="noreferrer">live trace</a></> : null}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
      <ScoreTable scores={scores} />
      {judge != null ? (
        <details>
          <summary style={soft}>LLM judge scores (shown only, never gates)</summary>
          <pre className="data" style={{ margin: 0, fontSize: "var(--text-sm)", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
            {JSON.stringify(judge, null, 2)}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

/** The selected operation's drafts, each with its eval and approval. */
export function EvalPanels({ operation, pollMs = EVAL_POLL_MS }: { operation: string; pollMs?: number }) {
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
    <div style={{ display: "grid", gap: "var(--sp-6)" }}>
      {approved?.operation === operation ? (
        <p role="status" style={{ margin: 0, fontWeight: "var(--weight-semibold)" }}>{approved.text}</p>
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
  const [started, setStarted] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const gate = draft.gate;
  const kindWord = draft.kind === "model" ? "Model" : "Prompt";

  const refresh = () =>
    Promise.all([
      client.invalidateQueries({ queryKey: registryOperationsKey(generation) }),
      client.invalidateQueries({ queryKey: registryPromptKey(generation) }),
      client.invalidateQueries({ queryKey: registryModelKey(generation) }),
      client.invalidateQueries({ queryKey: registryEstimateKey(generation) }),
    ]);
  const refreshOnConflict = async (error: unknown) => {
    if (error instanceof ApiError && error.status === 409) await refresh();
  };

  const estimate = useQuery({
    queryKey: registryEstimateKey(generation, draft, includeJudge),
    queryFn: () => getRegistryEvalEstimate(draft.kind, draft.name, includeJudge),
    enabled: !reviewOnly,
  });
  const evalId = started ?? gate.latest_eval_id;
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
      void client.invalidateQueries({ queryKey: registryOperationsKey(generation) });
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

  const start = useMutation({
    mutationFn: () => startRegistryEval(draft.kind, draft.name, includeJudge),
    onSuccess: async (accepted) => {
      // Watched from the start: even a run that is over by its first read
      // moves the gate.
      watched.current = true;
      setStarted(accepted.eval_id);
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
    <section aria-label={`Gate for ${draftTitle(draft).toLowerCase()} (${draft.name})`}
      style={{ display: "grid", gap: "var(--sp-3)", borderTop: "var(--hairline)", paddingTop: "var(--sp-4)" }}>
      <header style={row}>
        <h2 style={{ margin: 0, fontSize: "var(--text-md)" }}>
          {draftTitle(draft)} <span className="data" style={{ fontWeight: "normal" }}>{draft.name}</span>
        </h2>
        <StatusMark state={label.state} label={label.label} />
        {reviewOnly ? <Badge title="No eval gates this operation; the admin's review does">Review only</Badge> : null}
      </header>

      {reviewOnly ? (
        <p style={{ ...soft, margin: 0 }}>No eval covers {operation}: approving it rests on your review of the draft.</p>
      ) : (
        <div style={{ display: "grid", gap: "var(--sp-2)" }}>
          <h3 className="eyebrow" style={{ margin: 0 }}>Eval</h3>
          <p style={{ ...row, margin: 0 }}>
            {e ? (
              <>
                <span className="data">
                  {`≈ ${inr(e.estimate_inr)}; remaining today${e.remaining_cap_inr === null ? ": no cap" : ` ${inr(e.remaining_cap_inr)}`}`}
                </span>
                <span style={soft}>· {e.items} items{e.estimate_inr === 0 ? " · no recent runs to estimate from" : ""}</span>
              </>
            ) : estimate.isError ? (
              <span role="alert" className="field-error">{(estimate.error as Error).message}</span>
            ) : <span style={soft}>Estimating the cost…</span>}
          </p>
          <label style={{ ...row, fontSize: "var(--text-sm)" }}>
            <input type="checkbox" checked={includeJudge} onChange={(ev) => setIncludeJudge(ev.target.checked)} />
            {JUDGE_LABEL}
          </label>
          <div style={row}>
            <Button variant="primary" disabled={!canRun} busy={start.isPending} busyLabel="Starting"
              onClick={() => start.mutate()}>
              Run eval
            </Button>
            {overCap ? <span style={soft}>{OVER_CAP}</span> : null}
            {unsaved && !overCap ? <span style={soft}>{UNSAVED_EVAL}</span> : null}
          </div>
          {start.isError ? <p role="alert" className="field-error" style={{ margin: 0 }}>{(start.error as Error).message}</p> : null}
          {evalRun.data ? <EvalResult run={evalRun.data} langfuseUrl={langfuseUrl} /> : null}
          {evalRun.isError ? <p role="alert" className="field-error" style={{ margin: 0 }}>{(evalRun.error as Error).message}</p> : null}
        </div>
      )}

      <div style={{ display: "grid", gap: "var(--sp-2)" }}>
        <h3 className="eyebrow" style={{ margin: 0 }}>Approve</h3>
        {!gate.approvable && gate.problems.length > 0 ? (
          <ul id={problemsId} aria-label="Why it cannot be approved yet" style={list}>
            {gate.problems.map((p) => <li key={p}>{p}</li>)}
          </ul>
        ) : null}
        {rekey ? <p style={{ margin: 0, fontSize: "var(--text-sm)" }}><strong>Note:</strong> {rekey}</p> : null}
        <div style={{ ...row, alignItems: "end" }}>
          <Input label="Approval note" value={note} maxLength={2000} onChange={(ev) => setNote(ev.target.value)} />
          <Button variant="primary" disabled={!gate.approvable || unsaved} busy={approve.isPending} busyLabel="Approving"
            aria-describedby={!gate.approvable && gate.problems.length > 0 ? problemsId : undefined}
            onClick={() => approve.mutate()}>
            Approve
          </Button>
          {unsaved ? <span style={soft}>{UNSAVED_APPROVE}</span> : null}
        </div>
        {approve.isError ? <p role="alert" className="field-error" style={{ margin: 0 }}>{(approve.error as Error).message}</p> : null}
      </div>
    </section>
  );
}
