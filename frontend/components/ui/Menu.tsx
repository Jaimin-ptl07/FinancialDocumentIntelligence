"use client";

/** A dropdown menu: arrow keys move, typing jumps to an item, Escape closes
 *  and gives focus back to the trigger (Radix does the mechanics; this file
 *  only dresses it in tokens).
 *
 *    <Menu>
 *      <MenuTrigger asChild><Button>Options</Button></MenuTrigger>
 *      <MenuContent>
 *        <MenuItem onSelect={…}>Rename</MenuItem>
 *        <MenuSeparator />
 *        <MenuItem tone="danger" onSelect={…}>Delete</MenuItem>
 *      </MenuContent>
 *    </Menu> */

import { Check } from "lucide-react";
import { DropdownMenu } from "radix-ui";
import type { ComponentProps, ReactNode } from "react";

import { cn } from "./cn";
import { Shortcut } from "./Kbd";

/** Non-modal: the page behind stays in the accessibility tree rather than
 *  being hidden while still holding focusable controls (an axe failure).
 *  Focus still moves into the menu, and Escape or a click outside closes it. */
export function Menu({ modal = false, ...props }: ComponentProps<typeof DropdownMenu.Root>) {
  return <DropdownMenu.Root modal={modal} {...props} />;
}
export const MenuTrigger = DropdownMenu.Trigger;
export const MenuGroup = DropdownMenu.Group;
export const MenuRadioGroup = DropdownMenu.RadioGroup;

const ITEM =
  "relative flex cursor-default select-none items-center gap-2 rounded-sm px-2 py-1.5 text-sm text-fg outline-none " +
  "data-[highlighted]:bg-surface-2 data-[disabled]:pointer-events-none data-[disabled]:text-fg-subtle";

export function MenuContent({ className, align = "start", ...props }: ComponentProps<typeof DropdownMenu.Content>) {
  return (
    <DropdownMenu.Portal>
      <DropdownMenu.Content
        align={align}
        sideOffset={4}
        collisionPadding={8}
        className={cn("z-(--z-menu) min-w-44 rounded-md border border-line bg-surface-3 p-1 shadow-pop", className)}
        {...props}
      />
    </DropdownMenu.Portal>
  );
}

export function MenuItem({
  className,
  tone,
  icon,
  shortcut,
  children,
  ...props
}: ComponentProps<typeof DropdownMenu.Item> & {
  tone?: "danger";
  icon?: ReactNode;
  shortcut?: readonly string[];
}) {
  return (
    <DropdownMenu.Item className={cn(ITEM, tone === "danger" && "text-negative", className)} {...props}>
      {icon ? (
        <span aria-hidden="true" className="flex size-4 items-center justify-center text-fg-muted">
          {icon}
        </span>
      ) : null}
      <span className="flex-1">{children}</span>
      {shortcut ? <Shortcut keys={shortcut} /> : null}
    </DropdownMenu.Item>
  );
}

export function MenuCheckboxItem({ className, children, ...props }: ComponentProps<typeof DropdownMenu.CheckboxItem>) {
  return (
    <DropdownMenu.CheckboxItem className={cn(ITEM, "pl-7", className)} {...props}>
      <span aria-hidden="true" className="absolute left-2 flex size-4 items-center justify-center">
        <DropdownMenu.ItemIndicator>
          <Check className="size-3.5" />
        </DropdownMenu.ItemIndicator>
      </span>
      {children}
    </DropdownMenu.CheckboxItem>
  );
}

export function MenuRadioItem({ className, children, ...props }: ComponentProps<typeof DropdownMenu.RadioItem>) {
  return (
    <DropdownMenu.RadioItem className={cn(ITEM, "pl-7", className)} {...props}>
      <span aria-hidden="true" className="absolute left-2 flex size-4 items-center justify-center">
        <DropdownMenu.ItemIndicator>
          <Check className="size-3.5" />
        </DropdownMenu.ItemIndicator>
      </span>
      {children}
    </DropdownMenu.RadioItem>
  );
}

export function MenuLabel({ className, ...props }: ComponentProps<typeof DropdownMenu.Label>) {
  return <DropdownMenu.Label className={cn("px-2 py-1 text-xs font-medium text-fg-muted", className)} {...props} />;
}

export function MenuSeparator({ className, ...props }: ComponentProps<typeof DropdownMenu.Separator>) {
  return <DropdownMenu.Separator className={cn("-mx-1 my-1 h-px bg-line", className)} {...props} />;
}
