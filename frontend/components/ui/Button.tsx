import type { ButtonHTMLAttributes, ReactNode, Ref } from "react";

import { cx } from "./cx";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "sm" | "md" | "lg";

/** The class list for a button-looking element. Exported so a `next/link`
 *  that acts as a button (navigation, not an action) wears the same style:
 *  `<Link className={buttonClass("primary")}>`. One primary button per view:
 *  it is the only filled use of the accent. */
export function buttonClass(variant: ButtonVariant = "secondary", size: ButtonSize = "md", extra?: string) {
  return cx(
    "btn",
    variant === "primary" && "btn-primary",
    variant === "ghost" && "btn-ghost",
    variant === "danger" && "btn-danger",
    size === "sm" && "btn-sm",
    size === "lg" && "btn-lg",
    extra,
  );
}

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** Busy: disabled, announced via aria-busy, and labelled `busyLabel`
   *  (e.g. "Uploading") in place of the children when given. */
  busy?: boolean;
  busyLabel?: string;
  ref?: Ref<HTMLButtonElement>;
}

export function Button({
  variant = "secondary",
  size = "md",
  busy = false,
  busyLabel,
  type = "button",
  className,
  disabled,
  children,
  ref,
  ...rest
}: ButtonProps) {
  return (
    <button
      ref={ref}
      type={type}
      className={buttonClass(variant, size, className)}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      {...rest}
    >
      {busy && busyLabel ? busyLabel : children}
    </button>
  );
}

/** A button that is only an icon. `label` is required: it is the button's
 *  accessible name and its tooltip, since there are no words to read. */
export function IconButton({
  label,
  children,
  className,
  variant = "ghost",
  ...rest
}: Omit<ButtonProps, "aria-label" | "children" | "busyLabel"> & { label: string; children: ReactNode }) {
  return (
    <Button variant={variant} className={cx("btn-icon", className)} aria-label={label} title={rest.title ?? label} {...rest}>
      {children}
    </Button>
  );
}
