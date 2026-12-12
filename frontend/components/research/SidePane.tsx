"use client";

/** The third pane of the Research screens: Evidence, or a Research report.
 *  It sits beside the main column when the screen has room for it and lies
 *  over it otherwise. The parent must be a `relative` element inside an
 *  `@container` (the layout classes answer to the `@5xl` breakpoint). */

import { X } from "lucide-react";
import { type ReactNode, type RefObject, useEffect, useLayoutEffect, useRef, useState } from "react";

import { IconButton, cn } from "@/components/ui";

/** The container width, in px, from which the panes sit side by side: the
 *  `@5xl` breakpoint the layout classes use. */
export const WIDE = 1024;

/** Whether `ref`'s element is wide enough for side-by-side panes. */
export function useWide(ref: RefObject<HTMLElement | null>): boolean {
  const [wide, setWide] = useState(false);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setWide(el.clientWidth >= WIDE);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref]);
  return wide;
}

/** Escape closes the pane, unless a menu, popover or dialog took the key. */
export function useEscapeToClose(active: boolean, onClose: () => void) {
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  });
  useEffect(() => {
    if (!active) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      close.current();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [active]);
}

export function SidePane({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <aside
      aria-label={title}
      className={cn(
        "flex h-full w-full max-w-(--drawer-w) shrink-0 flex-col border-l border-line bg-surface-1",
        "absolute inset-y-0 right-0 z-(--z-drawer) shadow-overlay",
        "@5xl:static @5xl:z-auto @5xl:w-96 @5xl:max-w-none @5xl:shadow-none @7xl:w-112",
      )}
    >
      <header className="flex h-12 shrink-0 items-center justify-between gap-2 border-b border-line pl-4 pr-3">
        <h2 className="text-sm font-semibold text-fg">{title}</h2>
        <IconButton label={`Close ${title}`} size="sm" onClick={onClose}>
          <X aria-hidden="true" className="size-4" />
        </IconButton>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
    </aside>
  );
}
