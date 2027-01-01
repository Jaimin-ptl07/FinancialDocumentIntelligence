"use client";

/** Retry for a Report. A free one starts at once; one that costs money, or may,
 *  says so first and sends the cost it showed. The question opens in place, so
 *  it works inside a drawer or a table row. */

import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import type { Processing } from "@/lib/api/schema";
import { formatInr } from "@/lib/format";
import { type RetryOffer, type RetryProblem, offerOf, useRetry } from "@/lib/processing";

const PROBLEMS: Record<RetryProblem, string> = {
  used_up: "You have used up today's Retries.",
  gone: "This Report no longer exists.",
  failed: "The Retry could not be started. Try again in a moment.",
};

export function RetryProcessing({
  docId,
  name,
  processing,
  onStatus,
  onGone,
}: {
  docId: string;
  name: string;
  processing: Processing;
  /** The API answered with a newer status. */
  onStatus: (processing: Processing) => void;
  onGone: () => void;
}) {
  const { retry, pending } = useRetry(docId);
  const [question, setQuestion] = useState<(RetryOffer & { changed: boolean }) | null>(null);
  const [problem, setProblem] = useState<RetryProblem | null>(null);
  const button = useRef<HTMLButtonElement>(null);

  const send = async (offer: RetryOffer) => {
    setProblem(null);
    const outcome = await retry(offer);
    if (!outcome) return;
    if (outcome.kind === "cost_changed") {
      setQuestion({ ...offerOf(outcome.processing), changed: true });
      onStatus(outcome.processing);
      return;
    }
    setQuestion(null);
    if (outcome.kind === "status") onStatus(outcome.processing);
    else {
      setProblem(outcome.problem);
      if (outcome.problem === "gone") onGone();
    }
  };

  const press = () => {
    const offer = offerOf(processing);
    if (offer.inr === 0) void send(offer);
    else {
      setProblem(null);
      setQuestion({ ...offer, changed: false });
    }
  };

  const leave = () => {
    setQuestion(null);
    button.current?.focus();
  };

  return (
    <div className="flex max-w-full flex-col items-start gap-2">
      {problem === "gone" ? null : (
        <Button
          ref={button}
          size="sm"
          aria-label={`Retry ${name}`}
          aria-expanded={question !== null}
          busy={pending && !question}
          onClick={question ? leave : press}
        >
          Retry
        </Button>
      )}
      {question ? (
        <CostQuestion
          key={`${question.inr}-${question.changed}`}
          {...question}
          pending={pending}
          onAccept={() => void send(question)}
          onLeave={leave}
        />
      ) : null}
      {problem ? (
        <p role="alert" className="text-xs text-fg">
          {PROBLEMS[problem]}
        </p>
      ) : null}
    </div>
  );
}

function CostQuestion({
  inr,
  basis,
  changed,
  pending,
  onAccept,
  onLeave,
}: RetryOffer & { changed: boolean; pending: boolean; onAccept: () => void; onLeave: () => void }) {
  const panel = useRef<HTMLDivElement>(null);
  const id = useId();
  // The question is read out, and Tab goes on to its answers.
  useEffect(() => panel.current?.focus(), []);
  return (
    <div
      ref={panel}
      role="group"
      tabIndex={-1}
      aria-labelledby={`${id}-cost`}
      aria-describedby={basis ? `${id}-basis` : undefined}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault(); // or the drawer around it would close too
        onLeave();
      }}
      className="focus-ring flex max-w-sm flex-col gap-2 rounded-md border border-line bg-surface-2 p-3 text-xs text-fg"
    >
      <p id={`${id}-cost`} className="font-medium">
        {changed ? "The cost has changed. " : ""}
        {inr === null ? (
          "The cost of this Retry is not known."
        ) : (
          <>
            Cost of this Retry: <span className="tabular">{formatInr(inr)}</span>
          </>
        )}
      </p>
      {basis ? (
        <p id={`${id}-basis`} className="text-fg-muted">
          {basis}
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" busy={pending} busyLabel="Starting" onClick={onAccept}>
          {inr === null ? "Accept the unknown cost and retry" : "Accept the cost and retry"}
        </Button>
        <Button size="sm" variant="ghost" disabled={pending} onClick={onLeave}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
