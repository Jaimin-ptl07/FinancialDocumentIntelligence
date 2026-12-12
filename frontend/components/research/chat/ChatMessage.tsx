"use client";

/** One turn of the thread (UX3, #84; restyled for ADR-0028): the reader's
 *  question, then FDI's reply -- streamed while it is written, then the
 *  stored message with its verified Claims and citations.
 *
 *  - **Only the stored message is drawn as fact** (ADR-0012). While the
 *    answer streams its Claims are not attached yet, so the text is shown as
 *    "being written", with no citation chips and no verified marks.
 *  - Claims FDI could not verify sit in their own labelled section, never
 *    inline.
 *  - `activity` is the slot above the reply where the run's plan and
 *    progress are drawn (#85), with any Approval inline. */

import { BarChart3, Check, Copy, Download, FileText, RefreshCw } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useMemo, useState } from "react";

import { answerMarkdown, claimsCsv, downloadText, fileStem, hasFigureClaims } from "@/lib/answerExport";
import type { RunAnswer } from "@/lib/answerStream";
import { type Message, messageParts } from "@/lib/api/schema";
import { comparisonTables } from "@/lib/comparison";
import type { EvidenceTarget } from "@/components/evidence/EvidencePanel";
import { Button, Input, Menu, MenuContent, MenuItem, MenuTrigger, buttonClass } from "@/components/ui";
import { AnswerText, NotVerifiedBlock, type Numbered, VerifiedClaims, claimTarget, numberClaims } from "../AnswerView";
import { ComparisonTable } from "./ComparisonTable";
import { Markdown } from "./Markdown";

export function UserMessage({ message }: { message: Message }) {
  return (
    <div className="flex justify-end">
      <h3 className="sr-only">You asked</h3>
      <p className="max-w-xl whitespace-pre-wrap break-words rounded-lg bg-surface-2 px-3 py-2 text-base text-fg">
        {message.text}
      </p>
    </div>
  );
}

export interface ReplyActions {
  /** Receives the answer as Markdown with its numbered sources. */
  onCopy?: (text: string) => void;
  /** Ask the same question again, as a new turn. */
  onRetry?: () => void;
  onOpenReport?: () => void;
  openingReport?: boolean;
  /** The question this answers, to name an exported file. */
  question?: string;
  /** A Company's name by id, for the comparison table and the CSV. */
  companyName?: (id: string) => string | null;
}

const NO_STREAM_MARKS: ReadonlySet<number> = new Set();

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
  /** The run's plan and progress, drawn above the reply (#85). */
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
    <article aria-label={label} aria-busy={streaming || undefined} className="flex flex-col gap-4">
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
        <div className="flex flex-col gap-3 border-l-2 border-dashed border-line-strong pl-4">
          <Markdown text={stream.text} known={NO_STREAM_MARKS} />
          <p role="status" className="text-xs text-fg-muted">
            Writing the answer. Its claims and citations attach when it is stored; until then nothing here is marked
            verified.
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
      <div className="flex flex-col gap-2 rounded-md border border-line bg-surface-1 p-3">
        <p className="text-xs font-medium text-fg-muted">FDI needs to know</p>
        <p className="whitespace-pre-wrap text-base text-fg">{message.text}</p>
        {onReply ? (
          <form
            className="mt-1 flex gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (reply.trim()) onReply(reply.trim());
            }}
          >
            <label className="sr-only" htmlFor={`reply-${message.message_id}`}>
              Your answer
            </label>
            <Input
              id={`reply-${message.message_id}`}
              value={reply}
              onChange={(e) => setReply(e.target.value)}
              placeholder="Your answer"
            />
            <Button type="submit" variant="primary" disabled={!reply.trim()}>
              Answer
            </Button>
          </form>
        ) : null}
      </div>
    );
  }
  if (message.kind !== "answer") {
    return (
      <div className="flex flex-col gap-2">
        <div className="rounded-md border border-line bg-surface-2 px-3 py-2">
          <p className="text-xs font-medium text-fg-muted">{unansweredLabel(message)}</p>
          <p className="whitespace-pre-wrap text-base text-fg">{message.text}</p>
        </div>
        {actions?.onRetry ? (
          <div>
            <Button size="sm" variant="ghost" onClick={actions.onRetry}>
              <RefreshCw aria-hidden="true" className="size-3.5" />
              Ask again
            </Button>
          </div>
        ) : null}
      </div>
    );
  }
  return (
    <VerifiedAnswer message={message} activeEvidence={activeEvidence} onOpenEvidence={onOpenEvidence} actions={actions} />
  );
}

/** Where "Open in Financials" goes: only when every verified Claim that
 *  names a Company names the same one, and one of them carries a concept. */
export function financialsHref(numbered: Numbered): string | null {
  const companies = new Set(numbered.map((x) => x.claim.company_id).filter((id): id is string => Boolean(id)));
  if (companies.size !== 1) return null;
  const concept = numbered.find((x) => x.claim.concept)?.claim.concept;
  if (!concept) return null;
  const [company] = [...companies];
  return `/companies/${encodeURIComponent(company)}/financials?concept=${encodeURIComponent(concept)}`;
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
  const tables = useMemo(() => comparisonTables(numbered), [numbered]);
  const others = claims.filter((c) => c.status !== "verified");
  const activeNumbers = useMemo(
    () =>
      new Set(
        activeEvidence
          ? numbered.filter((x) => x.citations.some((c) => c.evidence_id === activeEvidence)).map((x) => x.n)
          : [],
      ),
    [numbered, activeEvidence],
  );
  const companyName = (id: string) => actions?.companyName?.(id) ?? id;
  const openClaim = (n: number) => {
    const target = claimTarget(numbered.find((x) => x.n === n));
    if (target) onOpenEvidence(target);
  };

  return (
    <div className="flex flex-col gap-4">
      <AnswerText text={message.text} numbered={numbered} activeEvidence={activeEvidence} onOpenEvidence={onOpenEvidence} />
      {tables.map((table) => (
        <ComparisonTable
          key={table.key}
          table={table}
          companyName={companyName}
          activeNumbers={activeNumbers}
          onOpen={openClaim}
        />
      ))}
      {numbered.length > 0 ? (
        <VerifiedClaims numbered={numbered} activeEvidence={activeEvidence} onOpenEvidence={onOpenEvidence} />
      ) : null}
      {notVerified.length > 0 || others.length > 0 ? <NotVerifiedBlock notVerified={notVerified} claims={others} /> : null}
      {actions ? <AnswerActions text={message.text} numbered={numbered} actions={actions} /> : null}
    </div>
  );
}

function AnswerActions({ text, numbered, actions }: { text: string; numbered: Numbered; actions: ReplyActions }) {
  const [copied, setCopied] = useState(false);
  const markdown = () => answerMarkdown(text, numbered);
  const stem = fileStem(actions.question ?? "", "answer");
  const financials = financialsHref(numbered);
  return (
    <div role="group" aria-label="Answer actions" className="-ml-2 flex flex-wrap items-center gap-1">
      {actions.onCopy ? (
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            actions.onCopy?.(markdown());
            setCopied(true);
          }}
        >
          {copied ? <Check aria-hidden="true" className="size-3.5" /> : <Copy aria-hidden="true" className="size-3.5" />}
          {copied ? "Copied" : "Copy"}
        </Button>
      ) : null}
      <Menu>
        <MenuTrigger asChild>
          <Button size="sm" variant="ghost">
            <Download aria-hidden="true" className="size-3.5" />
            Export
          </Button>
        </MenuTrigger>
        <MenuContent>
          <MenuItem onSelect={() => downloadText(`${stem}.md`, markdown(), "text/markdown;charset=utf-8")}>
            Answer as Markdown
          </MenuItem>
          <MenuItem
            disabled={!hasFigureClaims(numbered)}
            onSelect={() =>
              downloadText(
                `${stem}.csv`,
                claimsCsv(numbered, (id) => (id ? (actions.companyName?.(id) ?? null) : null)),
                "text/csv;charset=utf-8",
              )
            }
          >
            Verified figures as CSV
          </MenuItem>
        </MenuContent>
      </Menu>
      {financials ? (
        <Link href={financials} className={buttonClass("ghost", "sm")}>
          <BarChart3 aria-hidden="true" className="size-3.5" />
          Open in Financials
        </Link>
      ) : null}
      {actions.onRetry ? (
        <Button size="sm" variant="ghost" onClick={actions.onRetry}>
          <RefreshCw aria-hidden="true" className="size-3.5" />
          Ask again
        </Button>
      ) : null}
      {actions.onOpenReport ? (
        <Button
          size="sm"
          variant="ghost"
          onClick={actions.onOpenReport}
          busy={actions.openingReport}
          busyLabel="Opening report"
        >
          <FileText aria-hidden="true" className="size-3.5" />
          Open as research report
        </Button>
      ) : null}
    </div>
  );
}
