"use client";

/** One turn of the thread (UX3, #84): the Invitee's question, then FDI's
 *  reply -- streamed while it is written, then the stored message with its
 *  verified Claims and citations.
 *
 *  - **Only the stored message is drawn as fact** (ADR-0012). While the
 *    answer streams its Claims are not attached yet, so the text is shown as
 *    "being written", with no reference marks and no verified ticks.
 *  - Claims FDI could not verify sit in their own labelled block, never
 *    inline.
 *  - `activity` is the slot above the reply where the run's activity is
 *    drawn: the activity block (#85) -- plan, specialists, tool calls and
 *    inline Approvals. */

import { type ReactNode, useMemo, useState } from "react";

import type { RunAnswer } from "@/lib/answerStream";
import { type Message, messageParts } from "@/lib/api/schema";
import { claimFigure } from "@/lib/claims";
import type { EvidenceTarget } from "@/components/evidence/EvidencePanel";
import { CheckList, NotVerifiedBlock, citationTarget, numberClaims } from "../AnswerView";
import { CitationMark } from "../CitationMark";
import { StatusMark } from "../StatusMark";
import { Markdown } from "./Markdown";

export function UserMessage({ message }: { message: Message }) {
  return (
    <div className="chat-turn-user">
      <h3 className="sr-only">You asked</h3>
      <p className="chat-bubble">{message.text}</p>
    </div>
  );
}

export interface ReplyActions {
  onCopy?: (text: string) => void;
  onRetry?: () => void;
  onOpenReport?: () => void;
  openingReport?: boolean;
}

export function AssistantMessage({
  answer,
  stream,
  activity,
  activeEvidence,
  onOpenEvidence,
  onReply,
  actions,
}: {
  /** The stored reply, once there is one. */
  answer: Message | null;
  /** The reply as it streams (lib/answerStream). */
  stream?: RunAnswer;
  /** The run's activity block, drawn above the reply (#85). */
  activity?: ReactNode;
  activeEvidence: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
  onReply?: (text: string) => void;
  actions?: ReplyActions;
}) {
  const stored = answer ?? stream?.message ?? null;
  const streaming = !stored && stream?.phase === "streaming" && Boolean(stream.text);
  if (!stored && !streaming && !activity) return null;
  const label =
    stored?.kind === "clarification" ? "A question from FDI" : stored ? "FDI's answer" : "FDI's answer, being written";
  return (
    <article className="chat-turn-fdi" aria-label={label} aria-busy={streaming || undefined}>
      {activity ? <div data-slot="activity">{activity}</div> : null}
      {stored ? (
        <StoredReply
          message={stored}
          activeEvidence={activeEvidence}
          onOpenEvidence={onOpenEvidence}
          onReply={onReply}
          actions={actions}
        />
      ) : streaming && stream ? (
        <div className="chat-provisional">
          <Markdown text={stream.text} known={new Set()} />
          <p role="status" className="chat-provisional-note">
            Writing the answer. Its Claims and citations attach when it is stored; until then
            nothing here is marked verified.
          </p>
        </div>
      ) : null}
    </article>
  );
}

/** Why a reply holds no answer. A refusal is out of scope unless its scope
 *  names a Company FDI holds no Reports for (#136): that is not a question
 *  the Reports can't answer, but a Company FDI has none of. */
function unansweredLabel(message: Message): string {
  if (message.kind !== "refusal") return "Not answered";
  return typeof message.scope?.unknown_company === "string" ? "No Reports for this company" : "Out of scope";
}

function StoredReply({
  message,
  activeEvidence,
  onOpenEvidence,
  onReply,
  actions,
}: {
  message: Message;
  activeEvidence: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
  onReply?: (text: string) => void;
  actions?: ReplyActions;
}) {
  const [reply, setReply] = useState("");
  if (message.kind === "clarification") {
    return (
      <>
        <div className="eyebrow">FDI needs to know</div>
        <p className="chat-text">{message.text}</p>
        {onReply ? (
          <form
            className="flex"
            style={{ gap: "var(--sp-2)", marginTop: "var(--sp-3)" }}
            onSubmit={(e) => {
              e.preventDefault();
              if (reply.trim()) onReply(reply.trim());
            }}
          >
            <label className="sr-only" htmlFor={`reply-${message.message_id}`}>
              Your answer
            </label>
            <input
              id={`reply-${message.message_id}`}
              className="input"
              value={reply}
              onChange={(e) => setReply(e.target.value)}
              placeholder="Your answer"
            />
            <button type="submit" className="btn btn-primary" disabled={!reply.trim()}>
              Answer
            </button>
          </form>
        ) : null}
      </>
    );
  }
  if (message.kind !== "answer") {
    return (
      <>
        <div className="eyebrow">{unansweredLabel(message)}</div>
        <p className="chat-text chat-muted">{message.text}</p>
        {actions?.onRetry ? (
          <div className="chat-actions">
            <button type="button" className="btn btn-sm btn-ghost" onClick={actions.onRetry}>
              Retry
            </button>
          </div>
        ) : null}
      </>
    );
  }
  return (
    <VerifiedAnswer message={message} activeEvidence={activeEvidence} onOpenEvidence={onOpenEvidence} actions={actions} />
  );
}

function VerifiedAnswer({
  message,
  activeEvidence,
  onOpenEvidence,
  actions,
}: {
  message: Message;
  activeEvidence: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
  actions?: ReplyActions;
}) {
  const { claims, citations, notVerified } = messageParts(message);
  const numbered = useMemo(() => numberClaims(claims, citations), [claims, citations]);
  const known = useMemo(() => new Set(numbered.map((x) => x.n)), [numbered]);
  const others = claims.filter((c) => c.status !== "verified");
  const [copied, setCopied] = useState(false);

  const open = (n: number) => {
    const entry = numbered.find((x) => x.n === n);
    const first = entry?.citations[0];
    if (first) onOpenEvidence(citationTarget(first, entry?.claim.text));
    else if (entry?.claim.evidence_ids[0]) {
      onOpenEvidence({ evidence_id: entry.claim.evidence_ids[0], label: entry.claim.text });
    }
  };

  return (
    <>
      <Markdown
        text={message.text}
        known={known}
        renderMark={(n, key) => (
          <CitationMark
            key={key}
            n={n}
            label={`Show the Evidence for claim ${n}`}
            active={Boolean(
              activeEvidence &&
                numbered.find((x) => x.n === n)?.citations.some((c) => c.evidence_id === activeEvidence),
            )}
            onOpen={() => open(n)}
          />
        )}
      />

      {numbered.length > 0 ? (
        <details className="chat-claims">
          <summary>
            What FDI verified <span className="chat-muted">({numbered.length})</span>
          </summary>
          <ol>
            {numbered.map(({ n, claim, citations: cites }) => (
              <VerifiedRow
                key={claim.claim_id}
                n={n}
                claim={claim}
                citations={cites}
                activeEvidence={activeEvidence}
                onOpenEvidence={onOpenEvidence}
              />
            ))}
          </ol>
        </details>
      ) : null}

      {notVerified.length > 0 || others.length > 0 ? <NotVerifiedBlock notVerified={notVerified} claims={others} /> : null}

      {actions ? (
        <div className="chat-actions" aria-label="Answer actions" role="group">
          {actions.onCopy ? (
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={() => {
                actions.onCopy?.(message.text);
                setCopied(true);
              }}
            >
              {copied ? "Copied" : "Copy"}
            </button>
          ) : null}
          {actions.onRetry ? (
            <button type="button" className="btn btn-sm btn-ghost" onClick={actions.onRetry}>
              Retry
            </button>
          ) : null}
          {actions.onOpenReport ? (
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={actions.onOpenReport}
              disabled={actions.openingReport}
              aria-busy={actions.openingReport || undefined}
            >
              {actions.openingReport ? "Opening report" : "Open as research report"}
            </button>
          ) : null}
        </div>
      ) : null}
    </>
  );
}

function VerifiedRow({
  n,
  claim,
  citations,
  activeEvidence,
  onOpenEvidence,
}: {
  n: number;
  claim: ReturnType<typeof numberClaims>[number]["claim"];
  citations: ReturnType<typeof numberClaims>[number]["citations"];
  activeEvidence: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
}) {
  const [checks, setChecks] = useState(false);
  const figure = claimFigure(claim);
  return (
    <li>
      <div className="chat-claim-row">
        <span className="data chat-muted">{n}</span>
        <span className="chat-claim-text">
          {claim.text}
          {figure ? <span className="data chat-claim-figure">{figure}</span> : null}
        </span>
        <StatusMark status={claim.status} />
        {citations.map((c, i) => (
          <CitationMark
            key={c.evidence_id}
            n={n}
            label={`Show Evidence ${i + 1} of claim ${n} on page ${c.page ?? "unknown"}`}
            active={activeEvidence === c.evidence_id}
            onOpen={() => onOpenEvidence(citationTarget(c, claim.text))}
          />
        ))}
        <button
          type="button"
          className="btn btn-sm btn-ghost"
          aria-expanded={checks}
          onClick={() => setChecks((v) => !v)}
        >
          Checks
        </button>
      </div>
      {checks ? <CheckList claim={claim} /> : null}
    </li>
  );
}
