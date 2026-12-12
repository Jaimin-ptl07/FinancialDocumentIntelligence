"use client";

import { Tooltip as RadixTooltip } from "radix-ui";
import type { ReactElement, ReactNode } from "react";

import { Shortcut } from "./Kbd";

/** A short label for a control, shown on hover and on keyboard focus. Give
 *  `shortcut` to teach the key that does the same thing.
 *
 *  A tooltip never carries the only copy of something the reader needs: an
 *  icon-only button still has its own `aria-label`. */
export function Tooltip({
  content,
  shortcut,
  side = "top",
  children,
}: {
  content: ReactNode;
  shortcut?: readonly string[];
  side?: "top" | "right" | "bottom" | "left";
  /** One element that can take a ref and focus (a button, a link). */
  children: ReactElement;
}) {
  return (
    <RadixTooltip.Provider delayDuration={350} skipDelayDuration={150}>
      <RadixTooltip.Root>
        <RadixTooltip.Trigger asChild>{children}</RadixTooltip.Trigger>
        <RadixTooltip.Portal>
          <RadixTooltip.Content
            side={side}
            sideOffset={6}
            collisionPadding={8}
            className="z-(--z-toast) flex max-w-xs items-center gap-2 rounded-md border border-line bg-surface-3 px-2 py-1 text-xs text-fg shadow-pop"
          >
            {content}
            {shortcut ? <Shortcut keys={shortcut} /> : null}
          </RadixTooltip.Content>
        </RadixTooltip.Portal>
      </RadixTooltip.Root>
    </RadixTooltip.Provider>
  );
}
