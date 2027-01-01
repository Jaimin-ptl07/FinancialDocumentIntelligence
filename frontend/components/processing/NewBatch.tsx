"use client";

/** Makes a draft: a name and a spending limit. Nothing is processed by that. */

import { useRouter } from "next/navigation";
import { type FormEvent, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Input } from "@/components/ui/Input";
import { createBatch } from "@/lib/api/v1client";
import { parseInr } from "@/lib/batches";
import type { useSendOnce } from "@/lib/sendOnce";

import { LimitField } from "./LimitField";
import { problemText } from "./batchParts";

export function NewBatch({ sendOnce, onClose }: {
  /** From what outlives this dialog: closed and opened again, it still knows
   *  the Batch whose answer was lost. */
  sendOnce: ReturnType<typeof useSendOnce>;
  onClose: () => void;
}) {
  const router = useRouter();
  const form = useId();
  const nameInput = useRef<HTMLInputElement>(null);
  const limitInput = useRef<HTMLInputElement>(null);
  const underWay = useRef(false);
  const [name, setName] = useState("");
  const [limit, setLimit] = useState("");
  const [tried, setTried] = useState(false);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (underWay.current) return;
    setTried(true);
    const body = { name: name.trim(), spending_limit_inr: parseInr(limit) };
    if (!body.name) return nameInput.current?.focus();
    if (body.spending_limit_inr === null) return limitInput.current?.focus();
    const { spending_limit_inr } = body;
    underWay.current = true;
    setPending(true);
    setProblem(null);
    try {
      const made = await sendOnce(body, (key) => createBatch({ name: body.name, spending_limit_inr }, key));
      router.push(`/processing/${encodeURIComponent(made.id)}`);
    } catch (error) {
      setProblem(problemText(error, "the draft may have been made"));
      underWay.current = false;
      setPending(false);
      nameInput.current?.focus(); // the busy button has lost the focus
    }
  };

  return (
    <Dialog open onClose={pending ? () => {} : onClose} title="New Batch"
      description="A draft to gather Reports in. Nothing is processed until you start it."
      footer={
        <>
          <Button disabled={pending} onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form={form} busy={pending} busyLabel="Creating">Create draft</Button>
        </>
      }>
      <form id={form} noValidate onSubmit={(e) => void submit(e)} className="flex flex-col gap-4">
        <Input ref={nameInput} label="Name" value={name} maxLength={200} autoComplete="off" placeholder="IT services FY2024-26"
          onChange={(e) => setName(e.target.value)} error={tried && !name.trim() ? "Give it a name" : undefined} />
        <LimitField ref={limitInput} value={limit} tried={tried} onChange={setLimit} />
        {problem ? <p role="alert" className="text-sm text-fg">{problem}</p> : null}
      </form>
    </Dialog>
  );
}
