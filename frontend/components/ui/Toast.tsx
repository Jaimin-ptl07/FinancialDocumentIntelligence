"use client";

/** Transient notices, bottom-right. `useToast()` inside a `ToastProvider`
 *  (mounted once in app/providers.tsx) returns `toast({...})`.
 *
 *  - A failed toast is `role="alert"` and stays until dismissed: an error the
 *    analyst never saw is the worst kind. Everything else is `role="status"`
 *    and leaves on its own after `duration` ms (default 5s).
 *  - The state's colour sits only on the toast's left rule; the words carry
 *    the meaning. */

import type { ReactNode } from "react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";

import { Button } from "./Button";
import type { UiState } from "./StatusMark";
import { STATE_PRESENTATION } from "./StatusMark";

export interface ToastInput {
  title: ReactNode;
  description?: ReactNode;
  state?: UiState;
  /** ms before it leaves; `null` keeps it until dismissed. Failed toasts
   *  default to `null`. */
  duration?: number | null;
}

interface ToastItem extends ToastInput {
  id: number;
}

interface ToastApi {
  toast: (input: ToastInput) => number;
  dismiss: (id: number) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

export function useToast(): ToastApi {
  const api = useContext(ToastContext);
  if (!api) throw new Error("useToast() needs a <ToastProvider> above it");
  return api;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const next = useRef(1);

  const dismiss = useCallback((id: number) => setItems((all) => all.filter((t) => t.id !== id)), []);
  const toast = useCallback((input: ToastInput) => {
    const id = next.current++;
    setItems((all) => [...all, { ...input, id }]);
    return id;
  }, []);
  const api = useMemo(() => ({ toast, dismiss }), [toast, dismiss]);

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="ui-toasts" role="region" aria-label="Notifications">
        {items.map((t) => (
          <ToastView key={t.id} item={t} onDismiss={() => dismiss(t.id)} />
        ))}
      </div>
    </ToastContext.Provider>
  );
}

function ToastView({ item, onDismiss }: { item: ToastItem; onDismiss: () => void }) {
  const state = item.state ?? "neutral";
  const duration = item.duration !== undefined ? item.duration : state === "failed" ? null : 5_000;

  useEffect(() => {
    if (duration === null) return;
    const timer = setTimeout(onDismiss, duration);
    return () => clearTimeout(timer);
  }, [duration, onDismiss]);

  const glyph = STATE_PRESENTATION[state].glyph;
  return (
    <div className="ui-toast" data-state={state} role={state === "failed" ? "alert" : "status"}>
      <span aria-hidden="true" className="data">
        {glyph}
      </span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: "var(--weight-semibold)" }}>{item.title}</div>
        {item.description ? (
          <div style={{ color: "var(--ink-soft)", marginTop: "var(--sp-1)" }}>{item.description}</div>
        ) : null}
      </div>
      <Button variant="ghost" size="sm" onClick={onDismiss} aria-label="Dismiss notification">
        <span aria-hidden="true">✕</span>
      </Button>
    </div>
  );
}
