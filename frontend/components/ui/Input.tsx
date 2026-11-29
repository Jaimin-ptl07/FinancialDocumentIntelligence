"use client";

import type { InputHTMLAttributes, ReactNode, Ref } from "react";
import { useId } from "react";

import { cx } from "./cx";

/** Label, hint and error around one control, wired for assistive tech: the
 *  label names the control, and the hint and error describe it. Shared by
 *  Input and Select. */
export function Field({
  label,
  hint,
  error,
  id,
  hideLabel = false,
  children,
}: {
  label?: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  id: string;
  hideLabel?: boolean;
  children: ReactNode;
}) {
  return (
    <div>
      {label ? (
        <label htmlFor={id} className={cx("eyebrow field-label", hideLabel && "visually-hidden")}>
          {label}
        </label>
      ) : null}
      {children}
      {hint ? (
        <span id={`${id}-hint`} className="field-hint">
          {hint}
        </span>
      ) : null}
      {error ? (
        <span id={`${id}-error`} className="field-error" role="alert">
          {error}
        </span>
      ) : null}
    </div>
  );
}

/** `aria-describedby` for a control inside a Field. */
export function describedBy(id: string, hint?: ReactNode, error?: ReactNode, extra?: string) {
  const ids = [extra, hint ? `${id}-hint` : null, error ? `${id}-error` : null].filter(Boolean);
  return ids.length ? ids.join(" ") : undefined;
}

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "size"> {
  label?: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  hideLabel?: boolean;
  ref?: Ref<HTMLInputElement>;
}

/** A text-like input. With `label` it renders its own Field; without, it is
 *  the bare control (the caller labels it). */
export function Input({ label, hint, error, hideLabel, id, className, ref, "aria-describedby": extraDescribedBy, ...rest }: InputProps) {
  const generated = useId();
  const inputId = id ?? generated;
  const control = (
    <input
      ref={ref}
      id={inputId}
      className={cx("input", className)}
      aria-invalid={error ? true : undefined}
      aria-describedby={describedBy(inputId, hint, error, extraDescribedBy)}
      {...rest}
    />
  );
  if (!label && !hint && !error) return control;
  return (
    <Field id={inputId} label={label} hint={hint} error={error} hideLabel={hideLabel}>
      {control}
    </Field>
  );
}
