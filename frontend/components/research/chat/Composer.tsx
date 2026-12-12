"use client";

/** The composer (UX3, #84; restyled for ADR-0028): a multi-line question,
 *  the scope it is asked in, and Send -- or Stop while a run is answering.
 *  Enter sends; Shift+Enter starts a new line (and Enter while composing
 *  with an IME never sends).
 *
 *  `hero` is the new-conversation composer: taller, with the scope as a wide
 *  control above the question. `dock` is the one pinned under a thread, with
 *  the scope as a chip in its bar. */

import { ArrowUp, Square } from "lucide-react";
import { useEffect, useRef } from "react";

import { Button, Kbd, cn } from "@/components/ui";
import { type ScopeCompany, type ScopeContext, ScopePicker } from "./ScopePicker";

/** The question field's id: a suggested question hands focus to it. */
export const QUESTION_ID = "chat-question";

export function Composer({
  value,
  onChange,
  onSend,
  onStop,
  running,
  sending,
  stopping,
  scope,
  onScopeChange,
  context,
  onContextChange,
  fiscalYears,
  scopeOpen,
  onScopeOpenChange,
  placeholder = "Ask about the filed Reports",
  variant = "dock",
  autoFocus = false,
}: {
  value: string;
  onChange: (v: string) => void;
  onSend: (text: string) => void;
  /** Cancel the run that is answering. */
  onStop?: () => void;
  running: boolean;
  sending?: boolean;
  stopping?: boolean;
  scope: readonly ScopeCompany[];
  onScopeChange: (next: ScopeCompany[]) => void;
  context?: ScopeContext;
  onContextChange?: (next: ScopeContext) => void;
  fiscalYears?: readonly string[];
  scopeOpen?: boolean;
  onScopeOpenChange?: (open: boolean) => void;
  placeholder?: string;
  variant?: "dock" | "hero";
  autoFocus?: boolean;
}) {
  const area = useRef<HTMLTextAreaElement>(null);
  const canSend = Boolean(value.trim()) && !running && !sending;
  const send = () => {
    if (canSend) onSend(value.trim());
  };

  // Grow with the text, up to a third of the screen.
  useEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, Math.round(window.innerHeight / 3))}px`;
  }, [value]);

  const picker = (
    <ScopePicker
      value={scope}
      onChange={onScopeChange}
      context={context}
      onContextChange={onContextChange}
      fiscalYears={fiscalYears}
      disabled={running}
      variant={variant === "hero" ? "field" : "chip"}
      open={scopeOpen}
      onOpenChange={onScopeOpenChange}
    />
  );

  return (
    <form
      aria-label="Ask FDI"
      className={cn(
        "@container transition-ui flex flex-col rounded-lg border border-line-strong bg-surface-1 shadow-sm",
        "has-[textarea:focus-visible]:border-accent has-[textarea:focus-visible]:outline-2 has-[textarea:focus-visible]:outline-offset-2 has-[textarea:focus-visible]:outline-focus",
      )}
      onSubmit={(e) => {
        e.preventDefault();
        send();
      }}
    >
      {variant === "hero" ? <div className="p-2 pb-0">{picker}</div> : null}
      <label className="sr-only" htmlFor={QUESTION_ID}>
        Your question
      </label>
      <textarea
        id={QUESTION_ID}
        ref={area}
        rows={variant === "hero" ? 3 : 1}
        value={value}
        placeholder={placeholder}
        autoFocus={autoFocus}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            send();
          }
        }}
        className="w-full resize-none bg-transparent px-3 pb-1 pt-3 text-base text-fg outline-none! placeholder:text-fg-subtle"
      />
      <div className="flex items-center gap-2 p-2">
        {variant === "dock" ? picker : null}
        <span aria-hidden="true" className="ml-auto hidden shrink-0 items-center gap-1 text-xs text-fg-subtle @2xl:flex">
          <Kbd>Enter</Kbd> to send
          <span className="ml-2 inline-flex items-center gap-0.5">
            <Kbd>Shift</Kbd>
            <Kbd>Enter</Kbd>
          </span>
          for a new line
        </span>
        {running ? (
          <Button size="sm" className="shrink-0 @2xl:ml-0 ml-auto" onClick={onStop} disabled={!onStop} busy={stopping} busyLabel="Stopping">
            <Square aria-hidden="true" className="size-3 fill-current" />
            Stop
          </Button>
        ) : (
          <Button
            type="submit"
            size="sm"
            variant="primary"
            className="shrink-0 @2xl:ml-0 ml-auto"
            disabled={!canSend}
            aria-busy={sending || undefined}
          >
            <ArrowUp aria-hidden="true" className="size-3.5" />
            {sending ? "Sending" : "Send"}
          </Button>
        )}
      </div>
    </form>
  );
}
