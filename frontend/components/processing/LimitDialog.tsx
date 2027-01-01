"use client";

/** Changes a Batch's spending limit. That alone resumes nothing. */

import { type FormEvent, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import type { Batch } from "@/lib/api/schema";
import { parseInr } from "@/lib/batches";
import { formatInr } from "@/lib/format";

import { LimitField } from "./LimitField";

const AFTERWARDS: Record<Batch["status"], string | null> = {
  draft: null,
  running: "Below what is spent already, the Batch stops at its next paid step.",
  paused: "Nothing is resumed by this: press Resume afterwards.",
  finished: "Nothing is started by this: press Retry afterwards.",
};

export function LimitDialog({ batch, enough, onSave, onClose }: {
  batch: Batch;
  /** What the Batch needs to go on; null if it lacks nothing. */
  enough: number | null;
  /** What went wrong, or null. */
  onSave: (limit: number) => Promise<string | null>;
  onClose: () => void;
}) {
  const form = useId();
  const input = useRef<HTMLInputElement>(null);
  const underWay = useRef(false);
  const [value, setValue] = useState(String(enough ?? batch.spending_limit_inr));
  const [tried, setTried] = useState(false);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const limit = parseInr(value);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (underWay.current) return;
    setTried(true);
    if (limit === null) return input.current?.focus();
    underWay.current = true;
    setPending(true);
    setProblem(null);
    const wrong = await onSave(limit);
    underWay.current = false;
    setPending(false);
    if (wrong === null) return onClose();
    setProblem(wrong);
    input.current?.focus(); // the busy button has lost the focus
  };

  return (
    <Dialog open onClose={pending ? () => {} : onClose} title="Spending limit"
      description={`Now ${formatInr(batch.spending_limit_inr)}, of which ${formatInr(batch.spent_inr)} is spent.`}
      footer={
        <>
          <Button disabled={pending} onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form={form} busy={pending} busyLabel="Saving">Save limit</Button>
        </>
      }>
      <form id={form} noValidate onSubmit={(e) => void save(e)} className="flex flex-col gap-3">
        <LimitField ref={input} value={value} tried={tried} onChange={setValue}
          hint={enough !== null && limit !== null && limit < enough
            ? `Less than the ${formatInr(enough)} the Batch needs to go on` : undefined} />
        {AFTERWARDS[batch.status] ? <p className="text-sm font-medium text-fg">{AFTERWARDS[batch.status]}</p> : null}
        {problem ? <p role="alert" className="text-sm text-fg">{problem}</p> : null}
      </form>
    </Dialog>
  );
}
