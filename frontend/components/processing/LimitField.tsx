"use client";

import type { Ref } from "react";

import { Input } from "@/components/ui/Input";
import { parseInr } from "@/lib/batches";
import { formatInr } from "@/lib/format";

/** What a Batch's spending limit is, wherever one is set. */
export function LimitField({ value, tried, hint, onChange, ref }: {
  value: string;
  /** It was to be sent: say what is wrong. */
  tried: boolean;
  hint?: string;
  onChange: (value: string) => void;
  ref?: Ref<HTMLInputElement>;
}) {
  const amount = parseInr(value);
  return (
    <div className="flex flex-col gap-2">
      <Input ref={ref} label="Spending limit in INR" inputMode="decimal" autoComplete="off" className="tabular" value={value}
        onChange={(e) => onChange(e.target.value)} hint={amount === null ? hint : [`Read as ${formatInr(amount)}`, hint].filter(Boolean).join(". ")}
        error={tried && amount === null ? "Give a limit above 0, such as 5,000" : undefined} />
      <p className="text-xs text-fg-muted">
        The Batch stops before its next paid step once this much is recorded as spent. Calls under way are finished, and
        Azure may charge for more than FDI can record, so its bill can be somewhat higher.
      </p>
    </div>
  );
}
