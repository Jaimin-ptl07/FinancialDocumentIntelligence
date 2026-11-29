"use client";

/** The pinned composer (UX3, #84): a multi-line question, the scope picker,
 *  and Send -- or Stop while a run is answering. Enter sends; Shift+Enter
 *  starts a new line (and Enter while composing with an IME never sends). */

import { useEffect, useRef } from "react";

import { type ScopeCompany, ScopePicker } from "./ScopePicker";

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
  placeholder = "Ask about the filed Reports",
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
  placeholder?: string;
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

  return (
    <form
      className="chat-composer"
      aria-label="Ask FDI"
      onSubmit={(e) => {
        e.preventDefault();
        send();
      }}
    >
      <label className="sr-only" htmlFor="chat-question">
        Your question
      </label>
      <textarea
        id="chat-question"
        ref={area}
        rows={1}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            send();
          }
        }}
      />
      <div className="chat-composer-bar">
        <ScopePicker value={scope} onChange={onScopeChange} disabled={running} />
        <span className="chat-hint" aria-hidden="true">
          Enter to send · Shift+Enter for a new line
        </span>
        {running ? (
          <button
            type="button"
            className="btn btn-sm"
            onClick={onStop}
            disabled={!onStop || stopping}
            aria-busy={stopping || undefined}
          >
            <span aria-hidden="true">■</span> {stopping ? "Stopping" : "Stop"}
          </button>
        ) : (
          <button type="submit" className="btn btn-sm btn-primary" disabled={!canSend} aria-busy={sending || undefined}>
            {sending ? "Sending" : "Send"}
          </button>
        )}
      </div>
    </form>
  );
}
