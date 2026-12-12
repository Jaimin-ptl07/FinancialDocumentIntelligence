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

import { useMutation, useQuery } from "@tanstack/react-query";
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
  promptNames,
  registryOperationsKey,
  registryPromptKey,
  setUnsavedEdits,
  sharedPrompts,
  useRegistryAccess,
  useSessionGeneration,
} from "@/lib/llmRegistry";
import { Button, EmptyState, ErrorState, Input, Select, Skeleton, SkeletonText, StatusPill, cn } from "@/components/ui";
import { card, codeBox, refusal, soft, subhead, useRegistryRefresh } from "./shared";

export const PROD_NOTE = "drafting is done on local; promote with registry-export/import";
const EMPTY_TEXT = "The prompt text can't be empty.";
const FROM_CODE = "This draft came from code; discard it before editing.";
const SERVER_CHANGED = "The draft changed on the server. Reload it? (your edits will be lost)";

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
/** Added lines on the positive wash, removed ones on the negative wash. The
 *  diff's own leading `+` and `-` carry the meaning too, so it reads in
 *  greyscale. */
const lineClass: Record<DiffLine, string> = {
  add: "bg-positive-subtle text-fg",
  del: "bg-negative-subtle text-negative",
  hunk: "text-fg-subtle",
  file: "text-fg-subtle",
  same: "",
};

/** The server's unified diff, line by line in monospace. A named, focusable
 *  region: it scrolls, so a keyboard must be able to reach it. */
export function UnifiedDiff({ diff, label }: { diff: string; label: string }) {
  return (
    <pre role="region" aria-label={label} tabIndex={0} className={cn(codeBox, "whitespace-pre-wrap wrap-anywhere px-0")}>
      {diff.split("\n").map((line, i) => {
        const kind = lineKind(line, i);
        return (
          <span key={i} data-line={kind} className={cn("block px-3", lineClass[kind])}>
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
  const refresh = useRegistryRefresh();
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
  if (detail.isError && !prompt) {
    return <ErrorState title={`Prompt ${name} did not load`} error={detail.error} onRetry={() => void detail.refetch()} />;
  }
  // Wait for the environment too: prod must never flash the editor.
  if (!prompt || !access.known) {
    return (
      <div className={card} aria-busy="true">
        <span className="sr-only">Loading {name}</span>
        <Skeleton width="30%" height="1.25rem" />
        <SkeletonText lines={6} />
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
    <section aria-label={`Prompt ${name}`} className={cn(card, "@container")}>
      <header className="flex flex-wrap items-center gap-2">
        <h2 className="m-0 font-mono text-base font-medium text-fg">{name}</h2>
        {draft ? <StatusPill tone="info">{`Draft v${draft.version}`}</StatusPill> : <StatusPill>No draft</StatusPill>}
        {live ? <StatusPill tone="positive">{`Live v${live.version}`}</StatusPill> : null}
        {fromCode ? (
          <StatusPill title="The startup sync made this draft because the prompt changed in code">
            From code{draft.code_revision ? ` at ${draft.code_revision}` : ""}
          </StatusPill>
        ) : null}
        {dirty ? <StatusPill tone="warning">Unsaved changes</StatusPill> : null}
        {draft?.note ? <span className={cn(soft, "min-w-0 truncate")} title={draft.note}>{draft.note}</span> : null}
      </header>

      {prod ? <p className={cn(soft, "m-0")}>{PROD_NOTE}</p> : null}
      {!prod && fromCode ? <p className={cn(soft, "m-0")}>{FROM_CODE}</p> : null}

      <div className="grid grid-cols-1 gap-4 @3xl:grid-cols-2">
        {prod ? (
          <section aria-label={draft ? `Draft v${draft.version} text` : "Live text"} className="flex min-w-0 flex-col gap-2">
            <h3 className={subhead}>{draft ? `Draft v${draft.version}` : "Live"}</h3>
            <pre role="region" aria-label={readOnlyLabel} tabIndex={0} className={cn(codeBox, "whitespace-pre-wrap wrap-anywhere")}>{base}</pre>
          </section>
        ) : (
          <form onSubmit={onSubmit} className="flex min-w-0 flex-col gap-3">
            <div>
              <label htmlFor={`prompt-${name}`} className="eyebrow field-label">Prompt text</label>
              <textarea id={`prompt-${name}`} rows={18}
                className="transition-ui block w-full resize-y rounded-md border border-line-strong bg-surface-1 px-3 py-2 font-mono text-xs leading-relaxed text-fg focus:border-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus aria-invalid:border-negative-line" value={text} spellCheck={false}
                aria-invalid={blank || undefined}
                aria-describedby={blank ? `prompt-${name}-error` : undefined}
                onChange={(e) => { setText(e.target.value); edited(); }} />
              {blank ? <span id={`prompt-${name}-error`} className="field-error">{EMPTY_TEXT}</span> : null}
            </div>
            <Input label="Note" value={note} maxLength={2000} placeholder="What changed, for the history"
              onChange={(e) => { setNote(e.target.value); edited(); }} />
            <div className="flex flex-wrap items-center gap-2">
              <Button type="submit" variant="primary" disabled={blank || fromCode} busy={save.isPending} busyLabel="Saving">
                Save draft
              </Button>
              {notice && !save.isPending ? <span role="status" className={soft}>{notice}</span> : null}
            </div>
            {save.isError ? <p role="alert" className={refusal}>{(save.error as Error).message}</p> : null}
          </form>
        )}

        <section aria-label={live ? `vs live v${live.version}` : "vs live"} className="flex min-w-0 flex-col gap-2">
          <h3 className={subhead}>
            {live ? `Changes against live v${live.version}` : "Changes against live (nothing live yet)"}
          </h3>
          {diff ? <UnifiedDiff diff={diff} label={live ? `Diff against live v${live.version}` : "Diff against live"} /> : (
            <p className={cn(soft, "m-0 rounded-md border border-dashed border-line p-3")}>
              {draft ? "The draft is the same as live." : "No draft yet: the line diff shows once one is saved."}
            </p>
          )}
        </section>
      </div>

      {live && live.text != null ? (
        <details className="text-sm">
          <summary className="focus-ring cursor-pointer rounded-sm text-fg-muted hover:text-fg">Live v{live.version} text</summary>
          <pre role="region" aria-label={`Live v${live.version} text`} tabIndex={0}
            className={cn(codeBox, "mt-2 whitespace-pre-wrap wrap-anywhere")}>{live.text}</pre>
        </details>
      ) : null}

      {prod || (earlier.length === 0 && !draft) ? null : (
        <div className="flex flex-wrap items-end justify-between gap-4 border-t border-line pt-4">
          {earlier.length > 0 ? (
            <div className="flex items-end gap-2">
              <Select label="Start from version" value={from} onChange={(e) => setFrom(e.target.value)}
                options={[{ value: "", label: "Choose a version" },
                  ...earlier.map((v) => ({ value: String(v.version), label: `v${v.version} (${v.status})` }))]} />
              <Button disabled={from === ""} busy={load.isPending} busyLabel="Loading" onClick={onLoad}>
                Load
              </Button>
            </div>
          ) : <span />}
          {draft ? (
            confirming ? (
              <div className="flex flex-wrap items-center gap-2">
                <span className={soft}>Discard draft v{draft.version}? Its number is not reused.</span>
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
      {loaded ? <p className={cn(soft, "m-0")}>{loaded}</p> : null}
      {load.isError ? <p role="alert" className={refusal}>{(load.error as Error).message}</p> : null}
      {discard.isError ? <p role="alert" className={refusal}>{(discard.error as Error).message}</p> : null}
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
  const names = promptNames(op);
  const shared = sharedPrompts(list).get(operation);
  if (names.length === 0) {
    return <EmptyState title="No prompt to edit" description={`${operation} runs no prompt from the registry.`} />;
  }
  return (
    <div className="flex flex-col gap-6">
      {names.map((name) => (
        <div key={name} className="flex flex-col gap-2">
          {shared?.get(name) ? (
            <p className="m-0 flex items-center gap-2 text-sm text-fg-muted">
              <StatusPill tone="warning">Shared</StatusPill>
              <span>Shared with {shared.get(name)!.join(", ")}: a change here changes them too.</span>
            </p>
          ) : null}
          <PromptDraft name={name} />
        </div>
      ))}
    </div>
  );
}
