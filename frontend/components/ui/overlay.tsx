"use client";

/** The mechanics a Dialog and a Drawer share: a layer in a portal on <body>,
 *  Escape to close, focus moved in on open and given back on close, and --
 *  when modal -- focus held inside (Tab wraps) and the page behind kept
 *  from scrolling. */

import type { ReactNode, RefObject } from "react";
import { useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";

import { Button } from "./Button";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function focusables(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE));
}

export function useOverlay({
  open,
  modal,
  onClose,
  panel,
  initialFocus,
}: {
  open: boolean;
  modal: boolean;
  onClose: () => void;
  panel: RefObject<HTMLElement | null>;
  initialFocus?: RefObject<HTMLElement | null>;
}) {
  // The latest onClose, without re-running the open/close effect when a
  // caller passes a fresh closure each render.
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement as HTMLElement | null;
    const root = panel.current;
    if (root) {
      // The first control in the body, not the close button: opening a
      // dialog to fill something in should land on the thing to fill in.
      const body = root.querySelector<HTMLElement>(".ui-overlay-body");
      const target =
        initialFocus?.current ?? (body ? focusables(body)[0] : undefined) ?? focusables(root)[0] ?? root;
      target.focus();
    }

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        // A menu or popover open inside (or beside) the layer took this
        // Escape to close itself: one press closes one thing.
        if (event.defaultPrevented) return;
        event.stopPropagation();
        close.current();
        return;
      }
      if (!modal || event.key !== "Tab" || !panel.current) return;
      const items = focusables(panel.current);
      if (items.length === 0) {
        event.preventDefault();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);

    const overflow = document.body.style.overflow;
    if (modal) document.body.style.overflow = "hidden";

    return () => {
      document.removeEventListener("keydown", onKeyDown);
      if (modal) document.body.style.overflow = overflow;
      if (opener && typeof opener.focus === "function" && document.contains(opener)) opener.focus();
    };
  }, [open, modal, panel, initialFocus]);
}

export interface OverlayProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  /** One line under the title, announced as the layer's description. */
  description?: ReactNode;
  children?: ReactNode;
  /** Actions, right-aligned under the body. */
  footer?: ReactNode;
  initialFocus?: RefObject<HTMLElement | null>;
}

export function OverlayLayer({
  kind,
  modal,
  size,
  open,
  onClose,
  title,
  description,
  children,
  footer,
  initialFocus,
}: OverlayProps & { kind: "dialog" | "drawer"; modal: boolean; size?: "md" | "lg" }) {
  const panel = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  useOverlay({ open, modal, onClose, panel, initialFocus });

  if (!open || typeof document === "undefined") return null;
  return createPortal(
    <>
      {modal ? <div className="ui-scrim" data-kind={kind} aria-hidden="true" onClick={onClose} /> : null}
      <div
        ref={panel}
        role="dialog"
        aria-modal={modal}
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : undefined}
        tabIndex={-1}
        className={kind === "dialog" ? "ui-dialog" : "ui-drawer"}
        data-size={size}
      >
        <div className="ui-overlay-head">
          <div style={{ minWidth: 0 }}>
            <h2 id={titleId} className="display" style={{ fontSize: "var(--text-md)" }}>
              {title}
            </h2>
            {description ? (
              <p id={descriptionId} style={{ marginTop: "var(--sp-1)", fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
                {description}
              </p>
            ) : null}
          </div>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close">
            <span aria-hidden="true">✕</span>
          </Button>
        </div>
        <div className="ui-overlay-body">{children}</div>
        {footer ? (
          <div
            className="flex justify-end"
            style={{ gap: "var(--sp-2)", padding: "var(--sp-3) var(--sp-6)", borderTop: "1px solid var(--rule-soft)" }}
          >
            {footer}
          </div>
        ) : null}
      </div>
    </>,
    document.body,
  );
}
