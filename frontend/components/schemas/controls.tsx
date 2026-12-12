"use client";

/** Form controls the schema screens need that `components/ui` does not have
 *  yet: a labelled multi-line box and a labelled tick box. They sit beside
 *  `Input` and `Select` in one form, so they wear the same field chrome
 *  (`Field`, and the shared control class) and nothing else. */

import type { InputHTMLAttributes, ReactNode, TextareaHTMLAttributes } from "react";
import { useId } from "react";

import { Field } from "@/components/ui";
import { cn } from "@/components/ui/cn";

export function TextArea({
  label,
  hint,
  error,
  id,
  mono = false,
  ...rest
}: TextareaHTMLAttributes<HTMLTextAreaElement> & { label: ReactNode; hint?: ReactNode; error?: ReactNode; mono?: boolean }) {
  const generated = useId();
  const areaId = id ?? generated;
  const described = [hint ? `${areaId}-hint` : null, error ? `${areaId}-error` : null].filter(Boolean).join(" ");
  return (
    <Field id={areaId} label={label} hint={hint} error={error}>
      {/* The one shared control class, alone: it must match Input beside it. */}
      <textarea id={areaId} className={mono ? "input data" : "input"} aria-describedby={described || undefined} {...rest} />
    </Field>
  );
}

/** A tick box with its words beside it. */
export function Check({
  children,
  className,
  ...rest
}: Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & { children: ReactNode }) {
  return (
    <label className={cn("flex items-center gap-2 text-sm text-fg has-disabled:text-fg-subtle", className)}>
      <input type="checkbox" className="size-4 shrink-0 accent-accent" {...rest} />
      <span className="min-w-0">{children}</span>
    </label>
  );
}

/** A group of controls under one caption that is not a control's label. */
export function Group({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <div role="group" aria-label={label} className={className}>
      <p className="mb-1.5 text-xs font-medium text-fg-muted">{label}</p>
      {children}
    </div>
  );
}
