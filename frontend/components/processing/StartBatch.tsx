"use client";

/** What starting a Batch costs, as far as it is known, and the question before it. */

import { useEffect, useRef } from "react";

import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import type { Batch } from "@/lib/api/schema";
import { formatInr } from "@/lib/format";

import { reportsWord } from "./batchParts";

/** Reading the PDFs is all that can be told before. Until one is sent to Azure
 *  nobody has counted its pages. */
export function Estimate({ batch }: { batch: Batch }) {
  const inr = batch.estimated_ocr_inr;
  return (
    <p className="max-w-prose text-sm text-fg-muted">
      {inr > 0 ? (
        <>
          Reading the PDFs will cost <span className="tabular font-medium text-fg">at most about {formatInr(inr)}</span>.
          A PDF that was never sent counts as 500 pages, which is more than most have.
        </>
      ) : "No PDF is left to be read, so nothing is paid for that."}{" "}
      The questions to the models cost money too. How much is not known before.
    </p>
  );
}

export function StartBatch({ batch, problem, pending, onStart, onClose }: {
  batch: Batch;
  problem: string | null;
  pending: boolean;
  onStart: () => void;
  onClose: () => void;
}) {
  const limit = formatInr(batch.spending_limit_inr);
  const button = useRef<HTMLButtonElement>(null);
  // Busy, it has lost the focus.
  useEffect(() => { if (problem && !pending) button.current?.focus(); }, [problem, pending]);
  return (
    <Dialog open onClose={pending ? () => {} : onClose} title="Start this Batch?"
      footer={
        <>
          <Button disabled={pending} onClick={onClose}>Cancel</Button>
          <Button ref={button} variant="primary" busy={pending} busyLabel="Starting" onClick={onStart}>
            Start {reportsWord(batch.outcomes.unfinished)}
          </Button>
        </>
      }>
      <div className="flex flex-col gap-3 text-sm text-fg">
        <Estimate batch={batch} />
        <p className="tabular max-w-prose">
          {`The Batch stops at its limit of ${limit}, and goes on only after you have raised it and pressed Resume.`}
        </p>
        {batch.estimated_ocr_inr > batch.spending_limit_inr - batch.spent_inr ? (
          <p className="max-w-prose font-medium">That may be more than the limit: the Batch may stop before every PDF is read.</p>
        ) : null}
        <p className="max-w-prose text-fg-muted">Once it has started, no Report can be taken out of it.</p>
        {problem ? <p role="alert">{problem}</p> : null}
      </div>
    </Dialog>
  );
}
