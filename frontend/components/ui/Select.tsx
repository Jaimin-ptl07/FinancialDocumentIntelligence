"use client";

import type { ReactNode, Ref, SelectHTMLAttributes } from "react";
import { useId } from "react";

import { cx } from "./cx";
import { Field, describedBy } from "./Input";

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

export interface SelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, "size"> {
  label?: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  hideLabel?: boolean;
  /** Options as data; `children` (<option>s) also work. */
  options?: SelectOption[];
  ref?: Ref<HTMLSelectElement>;
}

/** A native <select>: the platform's own keyboard and screen-reader
 *  behaviour, styled as the ledger's input. */
export function Select({
  label,
  hint,
  error,
  hideLabel,
  options,
  id,
  className,
  children,
  ref,
  "aria-describedby": extraDescribedBy,
  ...rest
}: SelectProps) {
  const generated = useId();
  const selectId = id ?? generated;
  const control = (
    <select
      ref={ref}
      id={selectId}
      className={cx("input", className)}
      aria-invalid={error ? true : undefined}
      aria-describedby={describedBy(selectId, hint, error, extraDescribedBy)}
      {...rest}
    >
      {options?.map((o) => (
        <option key={o.value} value={o.value} disabled={o.disabled}>
          {o.label}
        </option>
      ))}
      {children}
    </select>
  );
  if (!label && !hint && !error) return control;
  return (
    <Field id={selectId} label={label} hint={hint} error={error} hideLabel={hideLabel}>
      {control}
    </Field>
  );
}
