"use client";

/** The model draft panel (R6, spec 2026-12-02 secs 5.6 and 10.2): an
 *  operation's live model config, its draft (if any) in a form, and a test
 *  call. The form fills prices from the known list prices as the admin types
 *  or picks a model (the server's own lookup, lib/llmRegistry `listPrices`)
 *  and says as of when; an unknown model must be priced by hand, and a
 *  list price may be overridden. Prices typed for one model never carry
 *  over to another. Eval, approval, history and rollback are their own
 *  panels.
 *
 *  Some operations' configs are part of a stage's cache key, so changing
 *  them makes the next run pay for that stage again: the panel says so as
 *  the admin edits, before anything is saved.
 *
 *  Unsaved edits are never dropped silently: a dirty form registers with
 *  lib/llmRegistry's unsaved-edits set (the operation list asks before
 *  leaving), warns on unload, and stays on the config it opened on while a
 *  refetch brings a newer one.
 *
 *  In prod nothing is drafted here (spec sec 5.8), but the test call stays:
 *  checking a deployment there is the point, and it changes nothing. */

import { useMutation, useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useId, useState, type FormEvent } from "react";

import type { RegistryModelConfig, RegistryModelDetail, RegistryModelDraftIn } from "@/lib/api/schema";
import {
  discardRegistryDraft,
  getRegistryModel,
  saveRegistryModelDraft,
  testRegistryModelCall,
} from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import {
  listPrices,
  modelKey,
  registryModelKey,
  setUnsavedEdits,
  useRegistryAccess,
  useSessionGeneration,
} from "@/lib/llmRegistry";
import { Button, EmptyState, ErrorState, Input, Skeleton, SkeletonText, StatusPill, cn } from "@/components/ui";
import { PROD_NOTE } from "./PromptDraft";
import { card, refusal, soft, subhead, useRegistryRefresh } from "./shared";

const row = "flex flex-wrap items-start gap-3";
/** A field label's height, so a control without a label lines up with its
 *  labelled neighbours. */
const spacer = <span className="eyebrow field-label" aria-hidden="true">&nbsp;</span>;

/** The server's checks (api/v1/llm_registry ModelDraftIn and
 *  validate_model_config), so a bad value is caught as it is typed. */
const DEPLOYMENT = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const DEPLOYMENT_PROBLEM = "Use letters, digits, '.', '_' and '-' (starting with a letter or digit), at most 64.";
const MAX_NAME = 64;
const MAX_PRICE = 100_000;
const MAX_TEMPERATURE = 2;
export const UNKNOWN_MODEL = "Prices are required for an unknown model.";
const BOTH_PRICES = "Enter both prices, or use the list prices.";
const SERVER_CHANGED = "The model config changed on the server. Reload it? (your edits will be lost)";

/** Changing these operations' configs re-keys a stage: what the next run
 *  pays for again. extract.field's read cache keys on the deployment (with
 *  the prompt hash; pipeline/extractor `engine_versions`), not on the
 *  model, temperature or prices; semantic.classify and fog.mapping key on
 *  the whole config, prices included (R2). */
export const REKEY = {
  "extract.field": "Changing the deployment re-reads every Field: the next extraction run pays to read each Field again.",
  "semantic.classify": "Any change to this config, even to the prices only, re-keys the stage: the next run re-classifies every document, and pays for it again.",
  "fog.mapping": "Any change to this config, even to the prices only, re-keys the stage: the next run re-maps every document, and pays for it again.",
} as const;

/** The fields of a model config that a stage's cache key can depend on. */
export type RekeyConfig = Pick<RegistryModelConfig,
  "model" | "deployment" | "temperature" | "input_usd_per_mtok" | "output_usd_per_mtok">;

/** What making `next` the operation's config would make the next run pay
 *  for again, judged against `live`; null when nothing is re-keyed. Shared
 *  by the form (as the admin edits) and the approve step (before the draft
 *  goes live). */
export function rekeyWarning(operation: string, live: RekeyConfig | null, next: RekeyConfig): string | null {
  if (live === null) return null;
  // Deployments are exact Azure names: compared as written, trimmed only.
  const deploymentChanged = next.deployment.trim() !== live.deployment.trim();
  if (operation === "extract.field") return deploymentChanged ? REKEY["extract.field"] : null;
  if (operation !== "semantic.classify" && operation !== "fog.mapping") return null;
  const modelChanged = modelKey(next.model) !== modelKey(live.model);
  const configChanged = modelChanged || deploymentChanged
    || next.temperature !== live.temperature
    || next.input_usd_per_mtok !== live.input_usd_per_mtok || next.output_usd_per_mtok !== live.output_usd_per_mtok;
  return configChanged ? REKEY[operation] : null;
}

const money = (n: number | null) => (n === null ? "—" : `$${n.toFixed(2)}`);
const priceText = (n: number | null) => (n === null ? "" : String(n));

/** A price's problem, or null. Up to 4 decimal places (numeric(10, 4)). */
function priceProblem(text: string): string | null {
  const t = text.trim();
  if (t === "") return null;
  if (/^\d+\.\d{5,}$/.test(t)) return "At most 4 decimal places.";
  if (!/^\d+(\.\d{1,4})?$/.test(t)) return "A price is a number like 2.5.";
  if (Number(t) > MAX_PRICE) return `At most ${MAX_PRICE.toLocaleString("en-US")}.`;
  return null;
}

function temperatureProblem(text: string): string | null {
  const t = text.trim();
  const n = Number(t);
  if (t === "" || !Number.isFinite(n) || n < 0 || n > MAX_TEMPERATURE) return "Between 0 and 2.";
  return null;
}

/** "gpt-4.1 (gpt41), temperature 0, $2.00 / $8.00 per M" */
const summary = (c: RegistryModelConfig) =>
  `${c.model} (${c.deployment}), temperature ${c.temperature}, ` +
  `${money(c.input_usd_per_mtok)} / ${money(c.output_usd_per_mtok)} per M`;

/** What a form opened on, so a newer server config is told apart. */
const openedOn = (d: RegistryModelDetail) =>
  `${d.draft?.id ?? "live"}:${d.draft?.updated_at ?? d.live?.id ?? ""}`;

/** Keyed by operation: a switch unmounts the old operation's form (and its
 *  unsaved-edits entry and pin) whole, so its edits can never be shown on,
 *  or saved to, the next operation. Leaving dirty edits is confirmLeave's
 *  question; back/forward does not ask, and then the edits go. */
export function ModelDraft({ operation }: { operation: string }) {
  return <OperationModelDraft key={operation} operation={operation} />;
}

function OperationModelDraft({ operation }: { operation: string }) {
  const generation = useSessionGeneration();
  const access = useRegistryAccess();
  const refresh = useRegistryRefresh();
  // Lives above the panel: a save remounts the panel on the new draft.
  const [notice, setNotice] = useState<string | null>(null);
  // While the form is dirty it stays on the config it opened on (pinned),
  // whatever a refetch brings; a changed server config is offered, not forced.
  const [pinned, setPinned] = useState<RegistryModelDetail | null>(null);
  const detail = useQuery({
    queryKey: registryModelKey(generation, operation),
    queryFn: () => getRegistryModel(operation),
    enabled: access.isAdmin,
  });
  const latest = detail.data;
  const onDirty = useCallback((dirty: boolean) => {
    setPinned((prev) => (dirty ? (prev ?? latest ?? null) : null));
  }, [latest]);

  if (access.known && !access.isAdmin) return null;
  const model = pinned ?? detail.data;
  if (detail.isError && !model) {
    const error = detail.error;
    if (error instanceof ApiError && error.status === 404) {
      return <EmptyState title="No model to configure" description={`${operation} has no model config in the registry.`} />;
    }
    return <ErrorState title="The model config did not load" error={error} onRetry={() => void detail.refetch()} />;
  }
  // Wait for the environment too: prod must never flash the form.
  if (!model || !access.context) {
    return (
      <div className={card} aria-busy="true">
        <span className="sr-only">Loading the {operation} model config</span>
        <Skeleton width="30%" height="1.25rem" />
        <SkeletonText lines={4} />
      </div>
    );
  }

  const changed = pinned !== null && detail.data !== undefined && openedOn(detail.data) !== openedOn(pinned);
  return (
    <>
      {changed ? (
        <p aria-live="polite"
          className="m-0 flex flex-wrap items-center gap-2 rounded-md border border-warning-line bg-warning-subtle px-3 py-2 text-sm text-fg">
          <span>{SERVER_CHANGED}</span>
          <Button size="sm" onClick={() => { setPinned(null); setNotice(null); }}>Reload</Button>
        </p>
      ) : null}
      {/* Keyed by what it opened on: once clean, a save, a discard or another
          admin's change starts the form afresh from the server. */}
      <ModelPanel key={openedOn(model)} detail={model} prod={access.context.env === "prod"}
        known={access.context.known_prices} asOf={access.context.prices_as_of}
        onChanged={refresh} onDirty={onDirty} notice={notice} setNotice={setNotice} />
    </>
  );
}

/** The form's prices: what the inputs hold, and whom they are for.
 *  `typedFor` is the `modelKey` of the model the admin typed them for; null
 *  means they are the list prices of the model in the form (empty for an
 *  unknown model) and follow it as it changes. */
interface Prices { input: string; output: string; typedFor: string | null }

function openingPrices(known: Record<string, number[]>, base: RegistryModelConfig | null): Prices {
  if (!base) return { input: "", output: "", typedFor: null };
  const list = listPrices(known, base.model);
  const [input, output] = [base.input_usd_per_mtok, base.output_usd_per_mtok];
  const unpriced = input == null || output == null;
  if (list && (unpriced || (input === list[0] && output === list[1]))) {
    return { input: String(list[0]), output: String(list[1]), typedFor: null };
  }
  if (unpriced) return { input: "", output: "", typedFor: null };
  return { input: priceText(input), output: priceText(output), typedFor: modelKey(base.model) };
}

function ModelPanel({ detail, prod, known, asOf, onChanged, onDirty, notice, setNotice }: {
  detail: RegistryModelDetail; prod: boolean; known: Record<string, number[]>; asOf: string;
  onChanged: () => Promise<unknown>; onDirty: (dirty: boolean) => void;
  notice: string | null; setNotice: (notice: string | null) => void;
}) {
  const { operation, live, draft } = detail;
  const base = draft ?? live;
  const [baseline, setBaseline] = useState(() => ({
    deployment: base?.deployment ?? "", model: base?.model ?? "",
    temperature: String(base?.temperature ?? 0), prices: openingPrices(known, base), note: draft?.note ?? "",
  }));
  const [deployment, setDeployment] = useState(baseline.deployment);
  const [modelName, setModelName] = useState(baseline.model);
  const [temperature, setTemperature] = useState(baseline.temperature);
  const [prices, setPrices] = useState<Prices>(baseline.prices);
  const [note, setNote] = useState(baseline.note);
  const [confirming, setConfirming] = useState(false);
  const id = useId();

  const list = listPrices(known, modelName);
  const usingList = prices.typedFor === null && list !== null;
  // Prices the admin typed for a model with list prices: say they differ.
  const differs = prices.typedFor !== null && list !== null;

  // Unsaved edits, shared with the prompt editors (lib/llmRegistry).
  const dirty = !prod && (deployment !== baseline.deployment || modelName !== baseline.model
    || temperature !== baseline.temperature || note !== baseline.note
    || prices.input !== baseline.prices.input || prices.output !== baseline.prices.output);
  useEffect(() => {
    setUnsavedEdits(id, dirty);
    onDirty(dirty);
  }, [id, dirty, onDirty]);
  useEffect(() => () => setUnsavedEdits(id, false), [id]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  /** A new model takes its list prices (none, if unknown): prices typed
   *  for another model never carry over. Only prices the admin typed for
   *  this very model are kept. */
  const chooseModel = (value: string) => {
    setModelName(value);
    setNotice(null);
    if (prices.typedFor !== null && prices.typedFor === modelKey(value)) return;
    const hit = listPrices(known, value);
    setPrices({ input: hit ? String(hit[0]) : "", output: hit ? String(hit[1]) : "", typedFor: null });
  };
  /** A typed price is the admin's, for the model in the form; once both
   *  equal that model's list prices it is list prices again, so the server
   *  fills them and records their date. */
  const typePrice = (side: "input" | "output", value: string) => {
    const next = { ...prices, [side]: value };
    const isList = list !== null && priceProblem(next.input) === null && priceProblem(next.output) === null
      && next.input.trim() !== "" && next.output.trim() !== ""
      && Number(next.input) === list[0] && Number(next.output) === list[1];
    setPrices({ ...next, typedFor: isList ? null : modelKey(modelName) });
    setNotice(null);
  };
  const useList = () => {
    if (list) setPrices({ input: String(list[0]), output: String(list[1]), typedFor: null });
  };

  // Problems, field by field.
  const deploymentError = deployment.trim() === "" ? "A deployment is required."
    : DEPLOYMENT.test(deployment) ? null : DEPLOYMENT_PROBLEM;
  const modelError = modelName.trim() === "" ? "A model is required."
    : modelName.trim().length > MAX_NAME ? `At most ${MAX_NAME} characters.` : null;
  const temperatureError = temperatureProblem(temperature);
  const inError = priceProblem(prices.input);
  const outError = priceProblem(prices.output);
  const missingPrice = !usingList && (prices.input.trim() === "" || prices.output.trim() === "");
  const pricesError = missingPrice ? (list === null ? UNKNOWN_MODEL : BOTH_PRICES) : null;
  const invalid = Boolean(deploymentError || modelError || temperatureError || inError || outError || pricesError);

  // What the next run would pay for again, judged against live.
  const effective: [number, number] = usingList ? list! : [Number(prices.input), Number(prices.output)];
  const rekey = rekeyWarning(operation, live, {
    model: modelName, deployment: deployment.trim(), temperature: Number(temperature),
    input_usd_per_mtok: effective[0], output_usd_per_mtok: effective[1],
  });

  /** A 409 means the draft moved on the server (approved, discarded,
   *  replaced) and a 404 that it is gone: read it again, so the form and
   *  the "changed on the server" note are not stale. */
  const refreshOnConflict = async (error: unknown) => {
    if (error instanceof ApiError && (error.status === 409 || error.status === 404)) await onChanged();
  };
  const save = useMutation({
    mutationFn: () => {
      const body: RegistryModelDraftIn = {
        deployment: deployment.trim(), model: modelName.trim(), temperature: Number(temperature),
      };
      // List prices are left to the server, which records their date.
      if (!usingList) {
        body.input_usd_per_mtok = prices.input.trim();
        body.output_usd_per_mtok = prices.output.trim();
      }
      body.note = note.trim() || null;
      return saveRegistryModelDraft(operation, body);
    },
    onSuccess: async (saved) => {
      setBaseline({ deployment, model: modelName, temperature, prices, note });
      onDirty(false);
      setNotice(`Model draft saved (v${saved.draft.version})`
        + (saved.prices_as_of ? `, list prices as of ${saved.prices_as_of}` : ""));
      await onChanged();
    },
    onError: refreshOnConflict,
  });
  const discard = useMutation({
    mutationFn: () => discardRegistryDraft("model", operation),
    onSuccess: async () => {
      setUnsavedEdits(id, false);
      onDirty(false);
      setNotice("Model draft discarded");
      await onChanged();
    },
    onError: refreshOnConflict,
  });
  // A test result belongs to the deployment it tested (the mutation's
  // variables) and shows only while that is the one in the form: an answer
  // to a superseded request never reads as the current deployment's.
  const test = useMutation({
    mutationFn: (name: string) => testRegistryModelCall(operation, name),
  });
  const current = deployment.trim();
  const testFresh = test.variables === current;

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (invalid || save.isPending) return;
    save.mutate();
  };
  const onDeployment = (value: string) => {
    setDeployment(value);
    setNotice(null);
  };

  // The price notes and the re-key note describe the price inputs.
  const pricesId = `${id}-prices`;
  const rekeyId = `${id}-rekey`;
  const priceNote = pricesError ?? (differs ? `prices differ from the list for ${modelName.trim()}` : null);
  const priceDescribedBy = [priceNote ? pricesId : null, rekey ? rekeyId : null].filter(Boolean).join(" ") || undefined;

  const result = test.data;
  const testCall = (
    <div className="flex flex-col">
      {spacer}
      <div className="flex flex-wrap items-center gap-2">
        <Button disabled={deploymentError !== null} busy={test.isPending && testFresh} busyLabel="Calling"
          title="Sends one small request to this deployment. Nothing is saved."
          onClick={() => test.mutate(current)}>
          Test call
        </Button>
        {testFresh && test.isSuccess && result ? (
          <span role="status" className={cn("text-sm", result.ok ? "text-fg-muted" : "text-negative")}>
            {result.ok
              ? `${current}: served by ${result.model_build ?? "(no model build reported)"}`
              : `${current}: test call failed: ${result.error_kind ?? "unknown"}`}
          </span>
        ) : null}
      </div>
      {testFresh && test.isError ? <p role="alert" className={cn(refusal, "mt-1")}>{(test.error as Error).message}</p> : null}
    </div>
  );

  return (
    <section aria-label={`Model config ${operation}`} className={card}>
      <header className="flex flex-wrap items-center gap-2">
        <h2 className="m-0 text-base font-semibold text-fg">Model configuration</h2>
        {draft ? <StatusPill tone="info">{`Draft v${draft.version}`}</StatusPill> : <StatusPill>No draft</StatusPill>}
        {dirty ? <StatusPill tone="warning">Unsaved changes</StatusPill> : null}
        {draft?.note ? <span className={cn(soft, "min-w-0 truncate")} title={draft.note}>{draft.note}</span> : null}
      </header>
      <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 rounded-md bg-surface-2 px-3 py-2 text-sm">
        <dt className="text-fg-muted">{live ? `Live v${live.version}` : "Live"}</dt>
        <dd className="m-0 font-mono text-xs leading-5 text-fg">{live ? summary(live) : <span className="font-sans text-sm text-fg-muted">Nothing live yet.</span>}</dd>
        {prod && draft ? (
          <>
            <dt className="text-fg-muted">{`Draft v${draft.version}`}</dt>
            <dd className="m-0 font-mono text-xs leading-5 text-fg">{summary(draft)}</dd>
          </>
        ) : null}
      </dl>

      {prod ? (
        <>
          <p className={cn(soft, "m-0")}>{PROD_NOTE}</p>
          <div className={row}>
            <div className="w-64">
              <Input label="Deployment" value={deployment} maxLength={MAX_NAME}
                error={deploymentError} onChange={(e) => onDeployment(e.target.value)} />
            </div>
            {testCall}
          </div>
        </>
      ) : (
        <form onSubmit={onSubmit} className="flex flex-col gap-4">
          <div className={row}>
            <div className="w-64">
              <Input label="Deployment" value={deployment} maxLength={MAX_NAME}
                error={deploymentError} onChange={(e) => onDeployment(e.target.value)} />
            </div>
            <div className="w-64">
              <Input label="Model" value={modelName} list={`models-${operation}`}
                error={modelError} onChange={(e) => chooseModel(e.target.value)} />
            </div>
            <datalist id={`models-${operation}`}>
              {Object.keys(known).map((m) => <option key={m} value={m} />)}
            </datalist>
            <div className="w-28">
              <Input label="Temperature" type="number" min={0} max={MAX_TEMPERATURE} step={0.1}
                value={temperature} error={temperatureError} className="tabular"
                onChange={(e) => { setTemperature(e.target.value); setNotice(null); }} />
            </div>
            {testCall}
          </div>
          <div className="flex flex-col gap-1">
            <h3 className={subhead}>Prices, for cost reporting</h3>
            <div className={row}>
              <div className="w-48">
                <Input label="Input $ per 1M tokens" inputMode="decimal" value={prices.input} className="tabular"
                  error={inError} aria-describedby={priceDescribedBy}
                  onChange={(e) => typePrice("input", e.target.value)} />
              </div>
              <div className="w-48">
                <Input label="Output $ per 1M tokens" inputMode="decimal" value={prices.output} className="tabular"
                  error={outError} aria-describedby={priceDescribedBy}
                  onChange={(e) => typePrice("output", e.target.value)} />
              </div>
              <div className="flex flex-col">
                {spacer}
                <div className="flex h-8 items-center">
                  {usingList ? <span className={soft}>prices as of {asOf}</span>
                    : list ? <Button variant="ghost" onClick={useList}>Use list prices</Button> : null}
                </div>
              </div>
            </div>
            {/* Live regions stay mounted so a change is announced. */}
            <p id={pricesId} role="status" className={cn("m-0 text-sm empty:hidden", pricesError ? "text-negative" : "text-fg-muted")}>
              {priceNote}
            </p>
          </div>
          <p id={rekeyId} role="status"
            className="m-0 rounded-md border border-warning-line bg-warning-subtle px-3 py-2 text-sm text-fg empty:hidden">
            {rekey ? <><strong className="font-semibold">Note:</strong> {rekey}</> : null}
          </p>
          <div className="max-w-xl">
            <Input label="Note" value={note} maxLength={2000} placeholder="What changed, for the history"
              onChange={(e) => setNote(e.target.value)} />
          </div>
          <div className="flex flex-wrap items-center gap-2 border-t border-line pt-4">
            <Button type="submit" variant="primary" disabled={invalid} busy={save.isPending} busyLabel="Saving">
              Save model draft
            </Button>
            {draft ? (
              confirming ? (
                <>
                  <span className={soft}>Discard model draft v{draft.version}? Its number is not reused.</span>
                  <Button variant="danger" busy={discard.isPending} onClick={() => discard.mutate()}>
                    Discard model draft v{draft.version}
                  </Button>
                  <Button variant="ghost" onClick={() => setConfirming(false)}>Keep</Button>
                </>
              ) : (
                <Button variant="danger" onClick={() => setConfirming(true)}>Discard model draft</Button>
              )
            ) : null}
            {notice && !save.isPending ? <span role="status" className={soft}>{notice}</span> : null}
          </div>
          {save.isError ? <p role="alert" className={refusal}>{(save.error as Error).message}</p> : null}
          {discard.isError ? <p role="alert" className={refusal}>{(discard.error as Error).message}</p> : null}
        </form>
      )}
    </section>
  );
}
