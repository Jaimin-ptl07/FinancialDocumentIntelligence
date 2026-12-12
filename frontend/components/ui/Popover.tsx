"use client";

import { Popover as RadixPopover } from "radix-ui";
import type { ComponentProps } from "react";

import { cn } from "./cn";

/** A small floating panel anchored to its trigger: a picker, a filter. It
 *  holds focus while open, closes on Escape or a click outside, and gives
 *  focus back to the trigger. */
export const Popover = RadixPopover.Root;
export const PopoverTrigger = RadixPopover.Trigger;
export const PopoverClose = RadixPopover.Close;

export function PopoverContent({ className, align = "start", ...props }: ComponentProps<typeof RadixPopover.Content>) {
  return (
    <RadixPopover.Portal>
      <RadixPopover.Content
        align={align}
        sideOffset={4}
        collisionPadding={8}
        className={cn("z-(--z-menu) rounded-md border border-line bg-surface-3 shadow-pop outline-none", className)}
        {...props}
      />
    </RadixPopover.Portal>
  );
}
