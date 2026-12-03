"use client";

/** The model draft panel (R6, spec 2026-12-02 secs 5.6 and 10.2): an
 *  operation's live model config, its draft (if any) in a form, and a test
 *  call. The form fills prices from the known list prices as the admin types
 *  or picks a model (the server's own lookup, lib/llmRegistry `listPrices`)
 *  and says as of when; an unknown model must be priced by hand, and a
 *  list price may be overridden. Eval, approval, history and rollback are
 *  their own panels.
 *
 *  Some operations' configs are part of a stage's cache key, so changing
 *  them makes the next run pay for that stage again: the panel says so as
 *  the admin edits, before anything is saved.
 *
 *  In prod nothing is drafted here (spec sec 5.8), but the test call stays:
 *  checking a deployment there is the point, and it changes nothing. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import type { RegistryModelConfig, RegistryModelDetail, RegistryModelDraftIn, RegistryTestCall } from "@/lib/api/schema";
import {
  discardRegistryDraft,
  getRegistryModel,
  saveRegistryModelDraft,
  testRegistryModelCall,
} from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import {
  listPrices,
  registryModelKey,
  registryOperationsKey,
  useRegistryAccess,
  useSessionGeneration,
} from "@/lib/llmRegistry";
import { Button, Input } from "@/components/ui";
import { PROD_NOTE } from "./PromptDraft";

const soft = { fontSize: "var(--text-sm)", color: "var(--ink-soft)" } as const;
const row = { display: "flex", flexWrap: "wrap", gap: "var(--sp-3)", alignItems: "start" } as const;

/** The server's checks (api/v1/llm_registry ModelDraftIn and
 *  validate_model_config), so a bad value is caught as it is typed. */
const DEPLOYMENT = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const DEPLOYMENT_PROBLEM = "Use letters, digits, '.', '_' and '-' (starting with a letter or digit), at most 64.";
const MAX_NAME = 64;
const MAX_PRICE = 100_000;
const MAX_TEMPERATURE = 2;
export const UNKNOWN_MODEL = "Prices are required for an unknown model.";
const BOTH_PRICES = "Enter both prices, or use the list prices.";

/** Changing these operations' configs re-keys a stage: what the next run
 *  pays for again. extract.field keys on the model; semantic.classify and
 *  fog.mapping on the whole config, prices included (R2). */
export const REKEY = {
  "extract.field": "Changing the model re-reads every Field: the next extraction run pays to read each Field again.",
  "semantic.classify": "Any change to this config, even to the prices only, re-keys the stage: the next run re-classifies every document, and pays for it again.",
  "fog.mapping": "Any change to this config, even to the prices only, re-keys the stage: the next run re-maps every document, and pays for it again.",
} as const;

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

export function ModelDraft({ operation }: { operation: string }) {
  const generation = useSessionGeneration();
  const access = useRegistryAccess();
  const client = useQueryClient();
  // Lives above the panel: a save remounts the panel on the new draft.
  const [notice, setNotice] = useState<string | null>(null);
  const detail = useQuery({
    queryKey: registryModelKey(generation, operation),
    queryFn: () => getRegistryModel(operation),
    enabled: access.isAdmin,
  });

  if (access.known && !access.isAdmin) return null;
  if (detail.isError) {
    const error = detail.error;
    if (error instanceof ApiError && error.status === 404) {
      return <p style={soft}>{operation} has no model config in the registry.</p>;
    }
    return <p role="alert">{(error as Error).message}</p>;
  }
  const model = detail.data;
  // Wait for the environment too: prod must never flash the form.
  if (!model || !access.context) return <p style={soft}>Loading the {operation} model config…</p>;

  const refresh = () =>
    Promise.all([
      client.invalidateQueries({ queryKey: registryOperationsKey(generation) }),
      client.invalidateQueries({ queryKey: registryModelKey(generation) }),
    ]);
  // Keyed by the config it opened on, so a save, a discard or another
  // admin's change starts the form afresh from what the server holds.
  const opened = `${model.draft?.id ?? "live"}:${model.draft?.updated_at ?? model.live?.id ?? ""}`;
  return (
    <ModelPanel key={opened} detail={model} prod={access.context.env === "prod"}
      known={access.context.known_prices} asOf={access.context.prices_as_of}
      onChanged={refresh} notice={notice} setNotice={setNotice} />
  );
}

function ModelPanel({ detail, prod, known, asOf, onChanged, notice, setNotice }: {
  detail: RegistryModelDetail; prod: boolean; known: Record<string, number[]>; asOf: string;
  onChanged: () => Promise<unknown>; notice: string | null; setNotice: (notice: string | null) => void;
}) {
  const { operation, live, draft } = detail;
  const base = draft ?? live;
  const baseList = base ? listPrices(known, base.model) : null;
  // Prices follow the model (list prices) until the admin types one.
  const startAuto = baseList !== null && (base?.input_usd_per_mtok == null
    || (base.input_usd_per_mtok === baseList[0] && base.output_usd_per_mtok === baseList[1]));

  const [deployment, setDeployment] = useState(base?.deployment ?? "");
  const [modelName, setModelName] = useState(base?.model ?? "");
  const [temperature, setTemperature] = useState(String(base?.temperature ?? 0));
  const [auto, setAuto] = useState(startAuto);
  const [inPrice, setInPrice] = useState(startAuto ? String(baseList![0]) : priceText(base?.input_usd_per_mtok ?? null));
  const [outPrice, setOutPrice] = useState(startAuto ? String(baseList![1]) : priceText(base?.output_usd_per_mtok ?? null));
  const [note, setNote] = useState(draft?.note ?? "");
  const [tested, setTested] = useState<RegistryTestCall | null>(null);
  const [confirming, setConfirming] = useState(false);

  const list = listPrices(known, modelName);
  const usingList = auto && list !== null;

  const chooseModel = (value: string) => {
    setModelName(value);
    setNotice(null);
    if (!auto) return;
    const hit = listPrices(known, value);
    setInPrice(hit ? String(hit[0]) : "");
    setOutPrice(hit ? String(hit[1]) : "");
  };
  const typePrice = (set: (v: string) => void) => (value: string) => {
    set(value);
    setAuto(false);
    setNotice(null);
  };
  const useList = () => {
    if (!list) return;
    setAuto(true);
    setInPrice(String(list[0]));
    setOutPrice(String(list[1]));
  };

  // Problems, field by field.
  const deploymentError = deployment.trim() === "" ? "A deployment is required."
    : DEPLOYMENT.test(deployment) ? null : DEPLOYMENT_PROBLEM;
  const modelError = modelName.trim() === "" ? "A model is required."
    : modelName.trim().length > MAX_NAME ? `At most ${MAX_NAME} characters.` : null;
  const temperatureError = temperatureProblem(temperature);
  const inError = priceProblem(inPrice);
  const outError = priceProblem(outPrice);
  const missingPrice = !usingList && (inPrice.trim() === "" || outPrice.trim() === "");
  const pricesError = missingPrice ? (list === null ? UNKNOWN_MODEL : BOTH_PRICES) : null;
  const invalid = Boolean(deploymentError || modelError || temperatureError || inError || outError || pricesError);

  // What the next run would pay for again, judged against live.
  const prices: [number, number] = usingList ? list! : [Number(inPrice), Number(outPrice)];
  const modelChanged = live !== null && modelName.trim() !== live.model;
  const configChanged = live !== null && (modelChanged || deployment.trim() !== live.deployment
    || Number(temperature) !== live.temperature
    || prices[0] !== live.input_usd_per_mtok || prices[1] !== live.output_usd_per_mtok);
  const rekey = operation === "extract.field" ? (modelChanged ? REKEY["extract.field"] : null)
    : operation === "semantic.classify" || operation === "fog.mapping"
      ? (configChanged ? REKEY[operation] : null) : null;

  const save = useMutation({
    mutationFn: () => {
      const body: RegistryModelDraftIn = {
        deployment: deployment.trim(), model: modelName.trim(), temperature: Number(temperature),
      };
      // List prices are left to the server, which records their date.
      if (!usingList) {
        body.input_usd_per_mtok = inPrice.trim();
        body.output_usd_per_mtok = outPrice.trim();
      }
      body.note = note.trim() || null;
      return saveRegistryModelDraft(operation, body);
    },
    onSuccess: async (saved) => {
      setNotice(`Model draft saved (v${saved.draft.version})`
        + (saved.prices_as_of ? `, list prices as of ${saved.prices_as_of}` : ""));
      await onChanged();
    },
  });
  const discard = useMutation({
    mutationFn: () => discardRegistryDraft("model", operation),
    onSuccess: async () => {
      setNotice("Model draft discarded");
      await onChanged();
    },
  });
  const test = useMutation({
    mutationFn: (name: string) => testRegistryModelCall(operation, name),
    onSuccess: setTested,
  });

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (invalid || save.isPending) return;
    save.mutate();
  };
  const onDeployment = (value: string) => {
    setDeployment(value);
    setTested(null);
    test.reset();
    setNotice(null);
  };

  const testCall = (
    <div style={{ display: "grid", gap: "var(--sp-1)", alignContent: "start" }}>
      <span className="eyebrow field-label" aria-hidden="true">&nbsp;</span>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--sp-2)", alignItems: "center" }}>
        <Button disabled={deploymentError !== null} busy={test.isPending} busyLabel="Calling"
          onClick={() => test.mutate(deployment.trim())}>
          Test call
        </Button>
        {tested && !test.isPending ? (
          <span role="status" style={soft}>
            {tested.ok
              ? (tested.model_build ? `Served by ${tested.model_build}` : "Served (no model build reported)")
              : `Test call failed: ${tested.error_kind ?? "unknown"}`}
          </span>
        ) : null}
      </div>
      {test.isError ? <p role="alert" className="field-error">{(test.error as Error).message}</p> : null}
    </div>
  );

  return (
    <section aria-label={`Model config ${operation}`} style={{ display: "grid", gap: "var(--sp-4)" }}>
      <header style={{ display: "flex", flexWrap: "wrap", alignItems: "baseline", gap: "var(--sp-2)" }}>
        <h2 style={{ margin: 0, fontSize: "var(--text-md)" }}>
          Model ▸ {draft ? `Draft v${draft.version}` : "No draft"}
        </h2>
        {draft?.note ? <span style={soft}>{draft.note}</span> : null}
      </header>
      <p style={soft}>
        {live ? <>Live v{live.version}: <span className="data">{summary(live)}</span></> : "Nothing live yet."}
        {prod && draft ? <> · Draft v{draft.version}: <span className="data">{summary(draft)}</span></> : null}
      </p>

      {prod ? (
        <>
          <p style={soft}>{PROD_NOTE}</p>
          <div style={row}>
            <Input label="Deployment" value={deployment} maxLength={MAX_NAME} className="data"
              error={deploymentError} onChange={(e) => onDeployment(e.target.value)} />
            {testCall}
          </div>
        </>
      ) : (
        <form onSubmit={onSubmit} style={{ display: "grid", gap: "var(--sp-3)" }}>
          <div style={row}>
            <Input label="Deployment" value={deployment} maxLength={MAX_NAME} className="data"
              error={deploymentError} onChange={(e) => onDeployment(e.target.value)} />
            <Input label="Model" value={modelName} list={`models-${operation}`} className="data"
              error={modelError} onChange={(e) => chooseModel(e.target.value)} />
            <datalist id={`models-${operation}`}>
              {Object.keys(known).map((m) => <option key={m} value={m} />)}
            </datalist>
            <Input label="Temperature" type="number" min={0} max={MAX_TEMPERATURE} step={0.1}
              value={temperature} error={temperatureError} style={{ width: "7rem" }}
              onChange={(e) => { setTemperature(e.target.value); setNotice(null); }} />
            {testCall}
          </div>
          <div style={row}>
            <Input label="Input $ per 1M tokens" inputMode="decimal" value={inPrice} className="data"
              error={inError} style={{ width: "9rem" }} onChange={(e) => typePrice(setInPrice)(e.target.value)} />
            <Input label="Output $ per 1M tokens" inputMode="decimal" value={outPrice} className="data"
              error={outError} style={{ width: "9rem" }} onChange={(e) => typePrice(setOutPrice)(e.target.value)} />
            <div style={{ display: "grid", gap: "var(--sp-1)", alignContent: "start" }}>
              <span className="eyebrow field-label" aria-hidden="true">&nbsp;</span>
              {usingList ? <span style={soft}>prices as of {asOf}</span>
                : list ? <Button variant="ghost" onClick={useList}>Use list prices</Button> : null}
            </div>
          </div>
          {pricesError ? <p className="field-error" style={{ margin: 0 }}>{pricesError}</p> : null}
          {rekey ? <p style={{ margin: 0, fontSize: "var(--text-sm)" }}><strong>Note:</strong> {rekey}</p> : null}
          <Input label="Note" value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} />
          <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--sp-2)", alignItems: "center" }}>
            <Button type="submit" variant="primary" disabled={invalid} busy={save.isPending} busyLabel="Saving">
              Save model draft
            </Button>
            {draft ? (
              confirming ? (
                <>
                  <span style={soft}>Discard model draft v{draft.version}? Its number is not reused.</span>
                  <Button variant="danger" busy={discard.isPending} onClick={() => discard.mutate()}>
                    Discard model draft v{draft.version}
                  </Button>
                  <Button variant="ghost" onClick={() => setConfirming(false)}>Keep</Button>
                </>
              ) : (
                <Button variant="danger" onClick={() => setConfirming(true)}>Discard model draft</Button>
              )
            ) : null}
            {notice && !save.isPending ? <span role="status" style={soft}>{notice}</span> : null}
          </div>
          {save.isError ? <p role="alert" className="field-error">{(save.error as Error).message}</p> : null}
          {discard.isError ? <p role="alert" className="field-error">{(discard.error as Error).message}</p> : null}
        </form>
      )}
    </section>
  );
}
