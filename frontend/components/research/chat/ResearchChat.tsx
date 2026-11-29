"use client";

/** Research, Claude-web style (UX3, #84, ADR-0019): history on the left, the
 *  thread in a readable centre column with the composer pinned under it, and
 *  -- on demand -- a right-hand panel for Evidence (the cited page or table,
 *  tethered), the run's activity (with its Approvals), or a Research report.
 *
 *  Answers stream over the Conversation's event feed (lib/useEventFeed, the
 *  fetch-based SSE of #70) and survive a reload: the feed replays from the
 *  start and lib/answerStream folds it to the same thread. Only the stored
 *  answer is drawn as fact (ADR-0012). */

import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";

import { streamFromEvents } from "@/lib/answerStream";
import type { Message } from "@/lib/api/schema";
import {
  cancelAgentRun,
  createConversation,
  createResearchSession,
  decideApproval,
  generateResearchReport,
  getAgentRun,
  getCompany,
  getConversation,
  listCompanyReports,
  listMessages,
  listResearchSessions,
  postMessage,
  setConversationScope,
} from "@/lib/api/v1client";
import { pendingApprovals, buildTimeline, type TimelineEvent } from "@/lib/timeline";
import { useConversationEvents } from "@/lib/useEventFeed";
import { EvidencePanel, type EvidenceTarget } from "@/components/evidence/EvidencePanel";
import { ReportPreview } from "@/components/reports/ResearchReports";
import { EmptyState } from "@/components/ui";
import { Timeline } from "../Timeline";
import { AssistantMessage, UserMessage } from "./ChatMessage";
import { Composer } from "./Composer";
import { ConversationList } from "./ConversationList";
import { RunStatusLine } from "./RunStatusLine";
import type { ScopeCompany } from "./ScopePicker";

const ACTIVE = new Set(["queued", "running", "awaiting_approval"]);

type Side =
  | { tab: "evidence"; target: EvidenceTarget }
  | { tab: "activity" }
  | { tab: "report"; reportId: string };

export function ResearchChat({
  conversationId,
  initialCompanyId = null,
}: {
  conversationId: string | null;
  /** A new Conversation starts scoped to this Company (`/research?company=`). */
  initialCompanyId?: string | null;
}) {
  const [side, setSide] = useState<Side | null>(null);
  const activeEvidence = side?.tab === "evidence" ? (side.target.evidence_id ?? null) : null;

  return (
    <div className="chat" data-side={side ? "open" : undefined}>
      <aside className="chat-rail">
        <ConversationList activeId={conversationId} />
      </aside>
      <main className="chat-main" aria-label="Research conversation">
        {conversationId ? (
          <ChatThread
            key={conversationId}
            conversationId={conversationId}
            activeEvidence={activeEvidence}
            onOpenEvidence={(target) => setSide({ tab: "evidence", target })}
            onShowActivity={() => setSide({ tab: "activity" })}
            onOpenReport={(reportId) => setSide({ tab: "report", reportId })}
            side={side}
          />
        ) : (
          <NewChat initialCompanyId={initialCompanyId} />
        )}
      </main>
      {side ? (
        <SidePanel
          side={side}
          conversationId={conversationId}
          onClose={() => setSide(null)}
          onTab={(tab) => setSide(tab === "activity" ? { tab } : side)}
          onOpenEvidence={(target) => setSide({ tab: "evidence", target })}
        />
      ) : null}
    </div>
  );
}

// ----------------------------------------------------------------- scope

function useScopeCompanies(ids: readonly string[]): ScopeCompany[] {
  const results = useQueries({
    queries: ids.map((id) => ({
      queryKey: ["company", id],
      queryFn: () => getCompany(id),
      staleTime: 5 * 60_000,
    })),
  });
  return ids.map((id, i) => ({ company_id: id, name: results[i]?.data?.name ?? "…" }));
}

// ------------------------------------------------------------- starters

/** Starter prompts for an empty Conversation, from the scope's filings:
 *  the latest Fiscal year the first Company has a Report for (and the one
 *  before it), or general prompts when nothing is in scope. */
export function starterPrompts(scope: readonly ScopeCompany[], fiscalYears: readonly string[]): string[] {
  const years = [...new Set(fiscalYears.filter(Boolean))].sort().reverse();
  const [latest, prior] = years;
  if (scope.length === 0) {
    return [
      "Which companies' Reports can I research here?",
      "Compare two companies' revenue from operations in their latest Fiscal year",
      "How did a company's operating margin change over the last three years?",
    ];
  }
  const name = scope[0].name;
  const fy = latest ?? "the latest Fiscal year";
  if (scope.length > 1) {
    const names = scope.map((c) => c.name).join(" and ");
    return [
      `Compare revenue from operations for ${names} in ${fy}`,
      `Which of ${names} had the higher net profit margin in ${fy}?`,
      `How do ${names} differ in current ratio in ${fy}?`,
    ];
  }
  return [
    `What was ${name}'s revenue from operations in ${fy}?`,
    prior ? `How did ${name}'s profit after tax change from ${prior} to ${fy}?` : `What was ${name}'s profit after tax in ${fy}?`,
    `Why did ${name}'s operating margin move in ${fy}?`,
  ];
}

// --------------------------------------------------------------- new chat

function NewChat({ initialCompanyId }: { initialCompanyId: string | null }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState("");
  const [scopeIds, setScopeIds] = useState<string[]>(initialCompanyId ? [initialCompanyId] : []);
  const scope = useScopeCompanies(scopeIds);
  const reports = useQuery({
    queryKey: ["company-reports", scopeIds[0]],
    queryFn: () => listCompanyReports(scopeIds[0]),
    enabled: scopeIds.length > 0,
  });
  const starters = starterPrompts(
    scope,
    (reports.data?.reports ?? []).map((r) => r.fiscal_year ?? ""),
  );

  const start = useMutation({
    mutationFn: async (text: string) => {
      const conversation = await createConversation({ company_ids: scopeIds });
      await postMessage(conversation.conversation_id, { message: text });
      return conversation;
    },
    onSuccess: (conversation) => {
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
      router.push(`/research/${conversation.conversation_id}`);
    },
  });

  return (
    <div className="chat-center">
      <div className="chat-scroll">
        <div className="chat-column chat-empty">
          <EmptyState
            eyebrow="Research"
            title={scope.length ? `Ask about ${scope.map((c) => c.name).join(", ")}` : "Ask about the filed Reports"}
            description="FDI plans the investigation, reads the Reports and answers only with figures it has verified against their Evidence. Anything it could not verify is listed apart."
          />
          <ul className="chat-starters" aria-label="Starter questions">
            {starters.map((s) => (
              <li key={s}>
                <button type="button" className="btn chat-starter" onClick={() => setDraft(s)}>
                  {s}
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>
      <div className="chat-dock">
        <div className="chat-column">
          <Composer
            value={draft}
            onChange={setDraft}
            onSend={(text) => start.mutate(text)}
            running={false}
            sending={start.isPending}
            scope={scope}
            onScopeChange={(next) => setScopeIds(next.map((c) => c.company_id))}
          />
          {start.isError ? <p role="alert" className="chat-small">{(start.error as Error).message}</p> : null}
        </div>
      </div>
    </div>
  );
}

// ----------------------------------------------------------------- thread

interface Turn {
  question: Message | null;
  answer: Message | null;
  runId: string | null;
}

/** Questions paired with their replies by run, in thread order. */
export function pairTurns(messages: readonly Message[]): Turn[] {
  const turns: Turn[] = [];
  const byRun = new Map<string, Turn>();
  for (const m of messages) {
    if (m.role === "user") {
      const turn = { question: m, answer: null, runId: m.run_id };
      turns.push(turn);
      if (m.run_id) byRun.set(m.run_id, turn);
    } else {
      const turn = m.run_id ? byRun.get(m.run_id) : undefined;
      if (turn && !turn.answer) turn.answer = m;
      else turns.push({ question: null, answer: m, runId: m.run_id });
    }
  }
  return turns;
}

function ChatThread({
  conversationId,
  activeEvidence,
  onOpenEvidence,
  onShowActivity,
  onOpenReport,
  side,
}: {
  conversationId: string;
  activeEvidence: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
  onShowActivity: () => void;
  onOpenReport: (reportId: string) => void;
  side: Side | null;
}) {
  const queryClient = useQueryClient();
  const conversation = useQuery({
    queryKey: ["conversation", conversationId],
    queryFn: () => getConversation(conversationId),
  });
  const messages = useQuery({
    queryKey: ["messages", conversationId],
    queryFn: () => listMessages(conversationId),
    // A fallback only: the stream announces the answer as it is stored.
    refetchInterval: (q) =>
      (q.state.data?.messages ?? []).some((m) => m.role === "user" && ACTIVE.has(m.run_status ?? "")) ? 5_000 : false,
  });
  const list = useMemo(() => messages.data?.messages ?? [], [messages.data]);
  const runs = list.filter((m) => m.role === "user" && m.run_id).length;
  const feed = useConversationEvents(conversationId, runs);
  const stream = useMemo(() => streamFromEvents(feed.events), [feed.events]);
  const eventsByRun = useMemo(() => {
    const out = new Map<string, TimelineEvent[]>();
    for (const e of feed.events) out.set(e.run_id, [...(out.get(e.run_id) ?? []), e]);
    return out;
  }, [feed.events]);
  const turns = useMemo(() => pairTurns(list), [list]);

  // A run that ended without its reply in the list: fetch the thread again
  // (the stored message, a failure notice, the new title).
  const ended = Object.values(stream.runs)
    .filter((r) => r.ended)
    .map((r) => r.runId)
    .sort()
    .join(",");
  useEffect(() => {
    if (!ended) return;
    const missing = ended.split(",").some((id) => !list.some((m) => m.role === "assistant" && m.run_id === id));
    if (missing) {
      void queryClient.invalidateQueries({ queryKey: ["messages", conversationId] });
      void queryClient.invalidateQueries({ queryKey: ["conversation", conversationId] });
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    }
  }, [ended, list, conversationId, queryClient]);

  const isActive = (t: Turn) => {
    if (!t.runId || t.answer) return false;
    const s = stream.runs[t.runId];
    if (s?.ended || s?.phase === "completed") return false;
    return ACTIVE.has(t.question?.run_status ?? "") || Boolean(s && !s.ended);
  };
  const activeTurn = [...turns].reverse().find(isActive) ?? null;

  const scopeIds = conversation.data?.company_ids ?? [];
  const scope = useScopeCompanies(scopeIds);
  const rescope = useMutation({
    mutationFn: (ids: string[]) => setConversationScope(conversationId, ids),
    onSuccess: (c) => {
      queryClient.setQueryData(["conversation", conversationId], c);
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
  });

  const [draft, setDraft] = useState("");
  const send = useMutation({
    mutationFn: (text: string) => postMessage(conversationId, { message: text }),
    onSuccess: () => {
      setDraft("");
      void queryClient.invalidateQueries({ queryKey: ["messages", conversationId] });
      void queryClient.invalidateQueries({ queryKey: ["conversation", conversationId] });
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
  });
  const stop = useMutation({
    mutationFn: (runId: string) => cancelAgentRun(runId),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["messages", conversationId] }),
  });

  const report = useMutation({
    mutationFn: async (question: string) => {
      const sessions = await listResearchSessions();
      const existing = sessions.sessions.find((s) => s.conversation_id === conversationId);
      const session =
        existing ??
        (await createResearchSession({
          title: conversation.data?.title || "Research",
          description: "",
          company_id: conversation.data?.company_id ?? null,
          conversation_id: conversationId,
        }));
      return generateResearchReport({
        research_session_id: session.research_session_id,
        kind: "financial_analysis",
        instructions: question ? `Write up the verified answer to: ${question}` : "",
      });
    },
    onSuccess: (accepted) => {
      void queryClient.invalidateQueries({ queryKey: ["research-sessions"] });
      onOpenReport(accepted.research_report_id);
    },
  });

  const end = useRef<HTMLDivElement>(null);
  const lastText = activeTurn?.runId ? (stream.runs[activeTurn.runId]?.text.length ?? 0) : 0;
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end" });
  }, [list.length, lastText]);

  return (
    <div className="chat-center">
      <header className="chat-head">
        <h2 className="chat-title">{conversation.data?.title || "Conversation"}</h2>
        <button
          type="button"
          className="btn btn-sm btn-ghost"
          aria-pressed={side?.tab === "activity"}
          onClick={onShowActivity}
        >
          Activity
        </button>
      </header>
      <div className="chat-scroll">
        <div className="chat-column">
          {messages.isError ? <p role="alert">{(messages.error as Error).message}</p> : null}
          {conversation.isError ? <p role="alert">{(conversation.error as Error).message}</p> : null}
          {turns.map((t, i) => {
            const runStream = t.runId ? stream.runs[t.runId] : undefined;
            const active = t === activeTurn;
            const question = t.question?.text ?? "";
            return (
              <div className="chat-turn" key={t.question?.message_id ?? t.answer?.message_id ?? i}>
                {t.question ? <UserMessage message={t.question} /> : null}
                <AssistantMessage
                  answer={t.answer}
                  stream={runStream}
                  activity={
                    active ? (
                      <RunStatusLine
                        events={(t.runId && eventsByRun.get(t.runId)) || []}
                        runStatus={t.question?.run_status ?? null}
                        onReview={onShowActivity}
                      />
                    ) : null
                  }
                  activeEvidence={activeEvidence}
                  onOpenEvidence={onOpenEvidence}
                  onReply={(text) => send.mutate(text)}
                  actions={{
                    onCopy: (text) => void navigator.clipboard?.writeText(text),
                    onRetry: question && !activeTurn ? () => send.mutate(question) : undefined,
                    onOpenReport: () => report.mutate(question),
                    openingReport: report.isPending && report.variables === question,
                  }}
                />
              </div>
            );
          })}
          {feed.problem ? <p role="alert" className="chat-small">{feed.problem}</p> : null}
          {report.isError ? <p role="alert" className="chat-small">{(report.error as Error).message}</p> : null}
          <div ref={end} />
        </div>
      </div>
      <div className="chat-dock">
        <div className="chat-column">
          <Composer
            value={draft}
            onChange={setDraft}
            onSend={(text) => send.mutate(text)}
            onStop={activeTurn?.runId ? () => stop.mutate(activeTurn.runId!) : undefined}
            running={Boolean(activeTurn)}
            sending={send.isPending}
            stopping={stop.isPending}
            scope={scope}
            onScopeChange={(next) => rescope.mutate(next.map((c) => c.company_id))}
            placeholder="Ask a follow-up. FDI builds on what it has already verified."
          />
          {[send, stop, rescope].map((m, i) =>
            m.isError ? (
              <p key={i} role="alert" className="chat-small">
                {(m.error as Error).message}
              </p>
            ) : null,
          )}
        </div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------- side

function SidePanel({
  side,
  conversationId,
  onClose,
  onTab,
  onOpenEvidence,
}: {
  side: Side;
  conversationId: string | null;
  onClose: () => void;
  onTab: (tab: "activity") => void;
  onOpenEvidence: (target: EvidenceTarget) => void;
}) {
  const title = side.tab === "evidence" ? "Evidence" : side.tab === "activity" ? "Activity" : "Research report";
  return (
    <aside className="chat-side" aria-label={title}>
      <header className="chat-side-head">
        <h2 className="eyebrow">{title}</h2>
        <span className="flex" style={{ gap: "var(--sp-1)" }}>
          {side.tab !== "activity" && conversationId ? (
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => onTab("activity")}>
              Activity
            </button>
          ) : null}
          <button type="button" className="btn btn-sm btn-ghost" onClick={onClose} aria-label={`Close ${title}`}>
            <span aria-hidden="true">×</span>
          </button>
        </span>
      </header>
      <div className="chat-side-body">
        {side.tab === "evidence" ? (
          <EvidencePanel target={side.target} />
        ) : side.tab === "report" ? (
          <ReportPreview
            reportId={side.reportId}
            activeEvidence={null}
            onOpenEvidence={onOpenEvidence}
          />
        ) : conversationId ? (
          <ActivityPanel conversationId={conversationId} />
        ) : null}
      </div>
    </aside>
  );
}

/** The Conversation's whole timeline with its Approvals -- S9's view, kept
 *  so nothing regresses until #85 moves it inline. */
function ActivityPanel({ conversationId }: { conversationId: string }) {
  const queryClient = useQueryClient();
  const messages = useQuery({
    queryKey: ["messages", conversationId],
    queryFn: () => listMessages(conversationId),
  });
  const runs = (messages.data?.messages ?? []).filter((m) => m.role === "user" && m.run_id).length;
  const feed = useConversationEvents(conversationId, runs);
  const waiting = pendingApprovals(buildTimeline(feed.events));
  const waitingRun = waiting[0]?.run_id ?? null;
  const run = useQuery({
    queryKey: ["agent-run", waitingRun],
    queryFn: () => getAgentRun(waitingRun!),
    enabled: Boolean(waitingRun),
  });
  const decide = useMutation({
    mutationFn: (v: { runId: string; approvalId: string; decision: "approve" | "reject" }) =>
      decideApproval(v.runId, v.approvalId, v.decision),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["agent-run"] });
      void queryClient.invalidateQueries({ queryKey: ["messages", conversationId] });
    },
  });
  // Answer text is the thread's, not the timeline's.
  const events = useMemo(() => feed.events.filter((e) => !e.type.startsWith("answer.")), [feed.events]);
  return (
    <>
      <Timeline
        events={events}
        status={feed.status}
        approvals={run.data?.approvals ?? []}
        deciding={decide.isPending ? (decide.variables?.approvalId ?? null) : null}
        onDecide={(runId, approvalId, decision) => decide.mutate({ runId, approvalId, decision })}
      />
      {decide.isError ? <p role="alert" className="chat-small">{(decide.error as Error).message}</p> : null}
    </>
  );
}
