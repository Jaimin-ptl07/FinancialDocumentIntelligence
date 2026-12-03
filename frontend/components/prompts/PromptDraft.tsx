"use client";

/** The prompt draft editor (R6, spec 2026-12-02 secs 5.5-5.6): a prompt's
 *  live text, its draft (if any) in an editor, and the server's unified line
 *  diff of the draft against live. Saving (with a note) creates the draft or
 *  replaces its text; a draft can start from live or from any earlier
 *  version, and can be discarded. Eval, approval, history and rollback are
 *  their own panels.
 *
 *  Unsaved edits are never dropped silently: a dirty editor says so, leaving
 *  it (another operation, a reload, loading a version over it) asks first,
 *  and when the server's draft changes underneath it the editor keeps the
 *  admin's text and offers to reload instead of replacing it.
 *
 *  In prod nothing is drafted here: the text is read-only and the screen says
 *  where drafting happens (spec sec 5.8). The server refuses those writes in
 *  prod anyway; hiding them is presentation. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useId, useState, type FormEvent } from "react";

import type { RegistryPromptDetail } from "@/lib/api/schema";
import { ApiError } from "@/lib/auth";
import {
  discardRegistryDraft,
  getRegistryPrompt,
  getRegistryPromptVersion,
  listRegistryOperations,
  saveRegistryPromptDraft,
} from "@/lib/api/v1client";
import {
  registryOperationsKey,
  registryPromptKey,
  setUnsavedEdits,
  sharedPrompts,
  useRegistryAccess,
  useSessionGeneration,
} from "@/lib/llmRegistry";
import { Badge, Button, Input, Select } from "@/components/ui";

export const PROD_NOTE = "drafting is done on local; promote with registry-export/import";
const EMPTY_TEXT = "The prompt text can't be empty.";
const FROM_CODE = "This draft came from code; discard it before editing.";
const SERVER_CHANGED = "The draft changed on the server. Reload it? (your edits will be lost)";

const soft = { fontSize: "var(--text-sm)", color: "var(--ink-soft)" } as const;
const box = {
  margin: 0, padding: "var(--sp-3)", border: "var(--hairline)", borderRadius: "var(--radius)",
  background: "var(--leaf)", fontFamily: "var(--font-data)", fontSize: "var(--text-sm)",
  whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: "32rem", overflow: "auto",
} as const;

/** One line of a unified diff. The `---`/`+++` file headers are the first
 *  two lines only: further down, `----` is a removed `---` (a markdown rule)
 *  and `+++x` an added `++x`. */
type DiffLine = "add" | "del" | "hunk" | "file" | "same";
const lineKind = (line: string, index: number): DiffLine => {
  if ((index === 0 && line.startsWith("---")) || (index === 1 && line.startsWith("+++"))) return "file";
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  return "same";
};
/** Added lines bold on the verified wash, removed ones struck through in the
 *  failed state's colours: glyph, weight and line as well as hue, so the
 *  diff reads in greyscale too. */
const lineStyle: Record<DiffLine, React.CSSProperties> = {
  add: { background: "var(--state-verified-bg)", fontWeight: "var(--weight-semibold)" },
  del: { background: "var(--state-failed-bg)", color: "var(--state-failed-fg)", textDecoration: "line-through" },
  hunk: { color: "var(--ink-soft)" },
  file: { color: "var(--ink-soft)" },
  same: {},
};

/** The server's unified diff, line by line in monospace. A named, focusable
 *  region: it scrolls, so a keyboard must be able to reach it. */
export function UnifiedDiff({ diff, label }: { diff: string; label: string }) {
  return (
    <pre role="region" aria-label={label} tabIndex={0} style={{ ...box, whiteSpace: "pre" }}>
      {diff.split("\n").map((line, i) => {
        const kind = lineKind(line, i);
        return (
          <span key={i} data-line={kind} style={{ display: "block", ...lineStyle[kind] }}>
            {line === "" ? " " : line}
          </span>
        );
      })}
    </pre>
  );
}

/** Which server state an editor opened on. */
const openedOn = (p: RegistryPromptDetail) =>
  `${p.draft?.version ?? "live"}:${p.draft?.hash ?? p.live?.hash ?? ""}`;

export function PromptDraft({ name }: { name: string }) {
  const generation = useSessionGeneration();
  const access = useRegistryAccess();
  const client = useQueryClient();
  // Lives above the panel: a save remounts the panel on the new draft.
  const [notice, setNotice] = useState<string | null>(null);
  // While the editor is dirty it stays on the detail it opened on (pinned),
  // whatever a refetch brings; a changed server draft is offered, not forced.
  const [pinned, setPinned] = useState<RegistryPromptDetail | null>(null);
  const detail = useQuery({
    queryKey: registryPromptKey(generation, name),
    queryFn: () => getRegistryPrompt(name),
  });
  const latest = detail.data;
  const onDirty = useCallback((dirty: boolean) => {
    setPinned((prev) => (dirty ? (prev ?? latest ?? null) : null));
  }, [latest]);

  const prompt = pinned ?? detail.data;
  if (detail.isError && !prompt) return <p role="alert">{(detail.error as Error).message}</p>;
  // Wait for the environment too: prod must never flash the editor.
  if (!prompt || !access.known) return <p style={soft}>Loading {name}…</p>;

  const refresh = () =>
    Promise.all([
      client.invalidateQueries({ queryKey: registryOperationsKey(generation) }),
      client.invalidateQueries({ queryKey: registryPromptKey(generation) }),
    ]);
  const changed = pinned !== null && detail.data !== undefined && openedOn(detail.data) !== openedOn(pinned);
  return (
    <>
      {changed ? (
        <p aria-live="polite" style={{ ...soft, color: "var(--state-awaiting-fg)", background: "var(--state-awaiting-bg)",
          border: "1px solid var(--state-awaiting-line)", borderRadius: "var(--radius)", padding: "var(--sp-2) var(--sp-3)",
          margin: 0, display: "flex", flexWrap: "wrap", gap: "var(--sp-2)", alignItems: "center" }}>
          <span>{SERVER_CHANGED}</span>
          <Button size="sm" onClick={() => { setPinned(null); setNotice(null); }}>Reload</Button>
        </p>
      ) : null}
      {/* Keyed by what it opened on: once clean, a save, a discard or another
          admin's change starts the editor afresh from the server. */}
      <PromptPanel key={openedOn(prompt)} prompt={prompt} prod={access.context?.env === "prod"}
        onChanged={refresh} onDirty={onDirty} notice={notice} setNotice={setNotice} />
    </>
  );
}

function PromptPanel({ prompt, prod, onChanged, onDirty, notice, setNotice }: {
  prompt: RegistryPromptDetail; prod: boolean; onChanged: () => Promise<unknown>;
  onDirty: (dirty: boolean) => void;
  notice: string | null; setNotice: (notice: string | null) => void;
}) {
  const { name, live, draft, diff } = prompt;
  const base = draft?.text ?? live?.text ?? "";
  const [baseline, setBaseline] = useState({ text: base, note: draft?.note ?? "" });
  const [text, setText] = useState(baseline.text);
  const [note, setNote] = useState(baseline.note);
  const [from, setFrom] = useState("");
  const [loaded, setLoaded] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const id = useId();

  const dirty = !prod && (text !== baseline.text || note !== baseline.note);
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

  /** A 409 means the draft moved on the server (approved, discarded,
   *  replaced): read it again, so the editor and diff are not stale. */
  const refreshOnConflict = async (error: unknown) => {
    if (error instanceof ApiError && error.status === 409) await onChanged();
  };
  const save = useMutation({
    mutationFn: () => saveRegistryPromptDraft(name, { text, note: note.trim() || null }),
    onSuccess: async (row) => {
      setBaseline({ text, note });
      onDirty(false);
      setLoaded(null);
      setNotice(`Draft saved (v${row.version})`);
      await onChanged();
    },
    onError: refreshOnConflict,
  });
  const discard = useMutation({
    mutationFn: () => discardRegistryDraft("prompt", name),
    onSuccess: async () => {
      setUnsavedEdits(id, false);
      onDirty(false);
      setNotice("Draft discarded");
      await onChanged();
    },
    onError: refreshOnConflict,
  });
  const load = useMutation({
    mutationFn: (version: number) => getRegistryPromptVersion(name, version),
    onSuccess: (row) => {
      setText(row.text ?? "");
      if (!note.trim()) setNote(`From v${row.version}`);
      setLoaded(`Loaded v${row.version} into the editor; save to make it the draft.`);
      setNotice(null);
      save.reset();
    },
  });

  const edited = () => {
    setNotice(null);
    save.reset();
  };
  const fromCode = draft?.origin === "code";
  const blank = text.trim() === "";
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (blank || fromCode || save.isPending) return;
    save.mutate();
  };
  const onLoad = () => {
    if (dirty && !window.confirm(`Load v${from} over your unsaved edits?`)) return;
    load.mutate(Number(from));
  };
  const earlier = prompt.history.filter((v) => v.status !== "draft");
  const readOnlyLabel = `${draft ? `Draft v${draft.version}` : "Live"} text (read-only)`;

  return (
    <section aria-label={`Prompt ${name}`} style={{ display: "grid", gap: "var(--sp-4)" }}>
      <header style={{ display: "flex", flexWrap: "wrap", alignItems: "baseline", gap: "var(--sp-2)" }}>
        <h2 style={{ margin: 0, fontSize: "var(--text-md)" }}>
          <span className="data">{name}</span> ▸ {draft ? `Draft v${draft.version}` : "No draft"}
        </h2>
        {fromCode ? (
          <Badge title="The startup sync made this draft because the prompt changed in code">
            From code{draft.code_revision ? ` at ${draft.code_revision}` : ""}
          </Badge>
        ) : null}
        {draft?.note ? <span style={soft}>{draft.note}</span> : null}
        {dirty ? <span style={{ fontSize: "var(--text-sm)", fontWeight: "var(--weight-semibold)" }}>Unsaved changes</span> : null}
      </header>

      {prod ? <p style={soft}>{PROD_NOTE}</p> : null}
      {!prod && fromCode ? <p style={soft}>{FROM_CODE}</p> : null}

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(22rem, 1fr))", gap: "var(--sp-4)" }}>
        {prod ? (
          <section aria-label={draft ? `Draft v${draft.version} text` : "Live text"}>
            <h3 className="eyebrow" style={{ margin: "0 0 var(--sp-2)" }}>{draft ? `Draft v${draft.version}` : "Live"}</h3>
            <pre role="region" aria-label={readOnlyLabel} tabIndex={0} style={box}>{base}</pre>
          </section>
        ) : (
          <form onSubmit={onSubmit} style={{ display: "grid", gap: "var(--sp-2)", alignContent: "start" }}>
            <label htmlFor={`prompt-${name}`} className="eyebrow field-label">Prompt text</label>
            <textarea id={`prompt-${name}`} className="input data" rows={16} value={text}
              aria-invalid={blank || undefined}
              aria-describedby={blank ? `prompt-${name}-error` : undefined}
              onChange={(e) => { setText(e.target.value); edited(); }} />
            {blank ? <span id={`prompt-${name}-error`} className="field-error">{EMPTY_TEXT}</span> : null}
            <Input label="Note" value={note} maxLength={2000} onChange={(e) => { setNote(e.target.value); edited(); }} />
            <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--sp-2)", alignItems: "center" }}>
              <Button type="submit" variant="primary" disabled={blank || fromCode} busy={save.isPending} busyLabel="Saving">
                Save draft
              </Button>
              {notice && !save.isPending ? <span role="status" style={soft}>{notice}</span> : null}
            </div>
            {save.isError ? <p role="alert" className="field-error">{(save.error as Error).message}</p> : null}
          </form>
        )}

        <section aria-label={live ? `vs live v${live.version}` : "vs live"}>
          <h3 className="eyebrow" style={{ margin: "0 0 var(--sp-2)" }}>
            {live ? `vs live v${live.version}` : "vs live (none)"}
          </h3>
          {diff ? <UnifiedDiff diff={diff} label={live ? `Diff against live v${live.version}` : "Diff against live"} /> : (
            <p style={soft}>{draft ? "The draft is the same as live." : "No draft yet: the line diff shows once one is saved."}</p>
          )}
        </section>
      </div>

      {live && live.text != null ? (
        <details>
          <summary style={soft}>Live v{live.version} text</summary>
          <pre role="region" aria-label={`Live v${live.version} text`} tabIndex={0} style={box}>{live.text}</pre>
        </details>
      ) : null}

      {prod ? null : (
        <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--sp-4)", alignItems: "end" }}>
          {earlier.length > 0 ? (
            <div style={{ display: "flex", gap: "var(--sp-2)", alignItems: "end" }}>
              <Select label="Start from version" value={from} onChange={(e) => setFrom(e.target.value)}
                options={[{ value: "", label: "Choose…" },
                  ...earlier.map((v) => ({ value: String(v.version), label: `v${v.version} (${v.status})` }))]} />
              <Button disabled={from === ""} busy={load.isPending} busyLabel="Loading" onClick={onLoad}>
                Load
              </Button>
            </div>
          ) : null}
          {draft ? (
            confirming ? (
              <div style={{ display: "flex", gap: "var(--sp-2)", alignItems: "center" }}>
                <span style={soft}>Discard draft v{draft.version}? Its number is not reused.</span>
                <Button variant="danger" busy={discard.isPending} onClick={() => discard.mutate()}>
                  Discard draft v{draft.version}
                </Button>
                <Button variant="ghost" onClick={() => setConfirming(false)}>Keep</Button>
              </div>
            ) : (
              <Button variant="danger" onClick={() => setConfirming(true)}>Discard draft</Button>
            )
          ) : null}
        </div>
      )}
      {loaded ? <p style={soft}>{loaded}</p> : null}
      {load.isError ? <p role="alert" className="field-error">{(load.error as Error).message}</p> : null}
      {discard.isError ? <p role="alert" className="field-error">{(discard.error as Error).message}</p> : null}
    </section>
  );
}

/** The selected operation's prompt editors: one per prompt it runs (live,
 *  or drafted with nothing live yet). A prompt shared with other operations
 *  says so, since editing it changes them all. Switching operation unmounts
 *  these editors, so the operation list asks first while one is dirty
 *  (lib/llmRegistry `confirmLeave`). */
export function PromptDrafts({ operation }: { operation: string }) {
  const access = useRegistryAccess();
  const generation = useSessionGeneration();
  const operations = useQuery({
    queryKey: registryOperationsKey(generation),
    queryFn: listRegistryOperations,
    enabled: access.isAdmin,
  });
  const list = operations.data ?? [];
  const op = list.find((o) => o.operation === operation);
  if (!access.isAdmin || !op) return null;
  const names = [...new Set([
    ...op.prompts.map((p) => p.name),
    ...op.drafts.filter((d) => d.kind === "prompt").map((d) => d.name),
  ])];
  const shared = sharedPrompts(list).get(operation);
  if (names.length === 0) return <p style={soft}>{operation} runs no prompt from the registry.</p>;
  return (
    <div style={{ display: "grid", gap: "var(--sp-8)" }}>
      {names.map((name) => (
        <div key={name} style={{ display: "grid", gap: "var(--sp-2)" }}>
          {shared?.get(name) ? (
            <p style={soft}>Shared with {shared.get(name)!.join(", ")}: a change here changes them too.</p>
          ) : null}
          <PromptDraft name={name} />
        </div>
      ))}
    </div>
  );
}
