"use client";

/** Retry for a Report. A free one starts at once; one that costs money, or may,
 *  says so first and sends the cost it showed. The question opens in place, so
 *  it works inside a drawer or a table row. */

import { AlertTriangle } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import type { Processing } from "@/lib/api/schema";
import { formatInr } from "@/lib/format";
import { type RetryOffer, type RetryProblem, type RetryRefusal, type RetryRoute, offerOf, useRetry } from "@/lib/processing";

const PROBLEMS: Record<RetryProblem, string> = {
  used_up: "You have used up today's Retries.",
  gone: "This Report no longer exists.",
  starting: "This Retry is still being started. Try again in a moment.",
  failed: "The Retry could not be started. Try again in a moment.",
  unknown: "No answer came, so the Retry may have started. Look again in a moment.",
  in_batch: "The Report is part of a Batch that holds it.",
  spending_limit: "The Batch has no room under its spending limit.",
};

/** Of these it is known that nothing was started. */
const NOTHING_STARTED: readonly RetryProblem[] = ["in_batch", "spending_limit"];

/** A Batch's Retry: where it is sent, and what to do when its money is used up. */
export interface BatchRetry extends RetryRoute {
  /** `moreNeededInr`: by how much the limit has to be raised, if known. */
  raiseLimit: (moreNeededInr: number | undefined) => void;
}

/** How long a changed cost is shown before it can be accepted: a second click
 *  meant for the old one must not accept it. */
const READ_FIRST_MS = 1_000;

/** `refused`: how often the API has asked again. `changed`: with another cost. */
type Question = RetryOffer & { refused: number; changed: boolean };

export function RetryProcessing({
  docId,
  name,
  processing,
  batch,
  onStatus,
  onGone,
  onLeave,
}: {
  docId: string;
  name: string;
  processing: Processing;
  /** The Batch that pays, if this is not the Report's own Retry. */
  batch?: BatchRetry;
  /** The API answered with a newer status. */
  onStatus: (processing: Processing) => void;
  onGone: () => void;
  /** This goes away, or has no button left, while the keyboard is in it. */
  onLeave: () => void;
}) {
  const { retry, pending } = useRetry(docId, processing, batch);
  const [question, setQuestion] = useState<Question | null>(null);
  const [problem, setProblem] = useState<(RetryRefusal & { raise?: () => void }) | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const leaving = useRef(onLeave);
  useEffect(() => {
    leaving.current = onLeave;
  }, [onLeave]);

  useLayoutEffect(() => {
    const node = root.current;
    return () => {
      if (node?.contains(document.activeElement)) leaving.current();
    };
  }, []);

  // A button that was busy has lost the focus; give it back with the answer.
  useEffect(() => {
    if (!problem) return;
    const at = document.activeElement;
    if (at !== document.body && !root.current?.contains(at)) return;
    if (button.current) button.current.focus();
    else leaving.current();
  }, [problem]);

  const send = async (offer: RetryOffer) => {
    setProblem(null);
    const outcome = await retry(offer);
    if (!outcome) return;
    if (outcome.kind === "cost_changed") {
      const next = offerOf(outcome.processing);
      setQuestion((asked) => ({ ...next, refused: (asked?.refused ?? 0) + 1, changed: next.inr !== offer.inr }));
      onStatus(outcome.processing);
      return;
    }
    setQuestion(null);
    if (outcome.kind === "status") onStatus(outcome.processing);
    else {
      // With the limit as it was when this was refused, not when the button is pressed.
      setProblem({ ...outcome, raise: () => batch?.raiseLimit(outcome.moreNeededInr) });
      if (outcome.problem === "gone") onGone();
    }
  };

  const press = (clicks: number) => {
    if (clicks > 1) return; // the rest of a double click
    if (question) {
      leave();
      return;
    }
    const offer = offerOf(processing);
    if (offer.inr === 0) void send(offer);
    else {
      setProblem(null);
      setQuestion({ ...offer, refused: 0, changed: false });
    }
  };

  const leave = () => {
    setQuestion(null);
    button.current?.focus();
  };

  return (
    <div ref={root} className="flex max-w-full flex-col items-start gap-2">
      {problem?.problem === "gone" ? null : (
        <Button
          ref={button}
          size="sm"
          aria-label={`Retry ${name}`}
          aria-expanded={question !== null}
          busy={pending && !question}
          onClick={(event) => press(event.detail)}
        >
          Retry
        </Button>
      )}
      {question ? (
        <CostQuestion
          key={question.refused} // each answer is read anew, also the same one
          {...question}
          pending={pending}
          onAccept={() => void send(question)}
          onLeave={leave}
        />
      ) : null}
      {problem ? (
        <p role="alert" className="text-xs text-fg">
          {problem.said ? `${problem.said}.` : PROBLEMS[problem.problem]}
          {NOTHING_STARTED.includes(problem.problem) ? " Nothing has been started." : ""}
        </p>
      ) : null}
      {batch && problem?.problem === "spending_limit" ? (
        <Button size="sm" onClick={problem.raise}>
          Raise the limit for this Retry
        </Button>
      ) : null}
    </div>
  );
}

function CostQuestion({
  inr,
  basis,
  refused,
  changed,
  pending,
  onAccept,
  onLeave,
}: Question & { pending: boolean; onAccept: () => void; onLeave: () => void }) {
  const panel = useRef<HTMLDivElement>(null);
  const id = useId();
  const [readable, setReadable] = useState(refused === 0);
  useEffect(() => {
    if (readable) return;
    const timer = setTimeout(() => setReadable(true), READ_FIRST_MS);
    return () => clearTimeout(timer);
  }, [readable]);
  // The question is read out, and Tab goes on to its answers.
  useEffect(() => panel.current?.focus(), []);
  return (
    <div
      ref={panel}
      role="group"
      tabIndex={-1}
      aria-labelledby={refused ? `${id}-refused ${id}-cost` : `${id}-cost`}
      aria-describedby={basis ? `${id}-basis` : undefined}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault(); // or the drawer around it would close too
        onLeave();
      }}
      className="focus-ring flex max-w-sm flex-col gap-2 rounded-md border border-line bg-surface-2 p-3 text-xs text-fg"
    >
      {refused ? (
        <p id={`${id}-refused`} className="flex items-start gap-1.5 font-medium">
          <AlertTriangle aria-hidden="true" className="mt-0.5 size-3 shrink-0 text-warning" />
          {changed ? "The cost has changed." : "The cost has to be accepted again."} Nothing has been started.
        </p>
      ) : null}
      <p id={`${id}-cost`} className="font-medium">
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
        <Button size="sm" busy={pending} busyLabel="Starting" disabled={!readable} onClick={onAccept}>
          {inr === null ? "Accept the unknown cost and retry" : "Accept the cost and retry"}
        </Button>
        <Button size="sm" variant="ghost" disabled={pending} onClick={onLeave}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
