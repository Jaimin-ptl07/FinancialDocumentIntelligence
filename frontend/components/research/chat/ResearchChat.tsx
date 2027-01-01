"use client";

/** Research (UX3, #84, ADR-0019; three panes per ADR-0028): the Conversation
 *  list | the thread with the composer pinned under it | the Evidence pane,
 *  which shows the exact source of a cited figure (or a Research report).
 *
 *  The Evidence pane is collapsible and remembers whether it is open; with
 *  nothing selected it says what it is for, so its place is always visible.
 *  When the screen is too narrow for three panes the list goes behind a
 *  button and the Evidence pane lies over the thread.
 *
 *  Answers stream over the Conversation's event feed (lib/useEventFeed, the
 *  fetch-based SSE of #70) and survive a reload: the feed replays from the
 *  start and lib/answerStream folds it to the same thread. Only the stored
 *  answer is drawn as fact (ADR-0012).
 *
 *  Each reply carries its run's plan and progress inline (UX4, #85,
 *  ADR-0021): the plan, the specialists and their tool calls, and any
 *  Approval, decided where it was asked. The same feed drives it
 *  (lib/activity). */

import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { PanelLeft, PanelRight } from "lucide-react";
import { useRouter } from "next/navigation";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import { activityByRun, buildActivity } from "@/lib/activity";
import { streamFromEvents } from "@/lib/answerStream";
import { type Message, messageParts } from "@/lib/api/schema";
import {
  cancelAgentRun,
  createConversation,
  createResearchSession,
  decideApproval,
  generateResearchReport,
  getAgentRun,
  getCompany,
  getConversation,
  listCompanies,
  listCompanyReports,
  listMessages,
  listResearchSessions,
  postMessage,
  resumeAgentRun,
  setConversationScope,
} from "@/lib/api/v1client";
import {
  recallContext,
  rememberContext,
  useConversationListOpen,
  useEvidencePaneOpen,
} from "@/lib/researchPrefs";
import { useSendOnce } from "@/lib/sendOnce";
import { useConversationEvents } from "@/lib/useEventFeed";
import { EvidencePanel, type EvidenceTarget } from "@/components/evidence/EvidencePanel";
import { ReportPreview } from "@/components/reports/ResearchReports";
import { ErrorState, IconButton, Skeleton, Tooltip, cn } from "@/components/ui";
import { SidePane, useEscapeToClose, useWide } from "../SidePane";
import { ActivityBlock } from "./ActivityBlock";
import { AssistantMessage, UserMessage } from "./ChatMessage";
import { Composer, QUESTION_ID } from "./Composer";
import { ConversationList } from "./ConversationList";
import { PromptCards } from "./PromptCards";
import { fiscalYearOptions, recentFiscalYears, suggestedPrompts, type SuggestedPrompt } from "./prompts";
import { EMPTY_CONTEXT, type ScopeCompany, type ScopeContext, messageContext } from "./ScopePicker";

const ACTIVE = new Set(["queued", "running", "awaiting_approval"]);

type Side = { tab: "evidence"; target: EvidenceTarget } | { tab: "report"; reportId: string };

const COLUMN = "mx-auto w-full max-w-3xl px-4 @3xl:px-6";

export function ResearchChat({
  conversationId,
  initialCompanyId = null,
}: {
  conversationId: string | null;
  /** A new Conversation starts scoped to this Company (`/research?company=`). */
  initialCompanyId?: string | null;
}) {
  const [side, setSide] = useState<Side | null>(null);
  const [paneOpen, setPaneOpen] = useEvidencePaneOpen();
  const [listOpen, setListOpen] = useConversationListOpen();
  // On a narrow screen the list is a drawer over the thread, closed until asked for.
  const [drawer, setDrawer] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const wide = useWide(root);

  const activeEvidence = side?.tab === "evidence" ? (side.target.evidence_id ?? null) : null;
  const listShown = wide ? listOpen : drawer;
  // Beside the thread the pane keeps its place even when empty; over the
  // thread it appears only when there is something to show.
  const paneShown = Boolean(conversationId) && paneOpen && (wide || side !== null);
  const openSide = (next: Side) => {
    setSide(next);
    setPaneOpen(true);
  };
  const closePane = () => {
    setSide(null);
    setPaneOpen(false);
  };

  useEscapeToClose(paneShown, closePane);

  const listToggle = (
    <Tooltip content={listShown ? "Hide conversations" : "Show conversations"} side="bottom">
      <IconButton
        label={listShown ? "Hide conversations" : "Show conversations"}
        title=""
        aria-expanded={listShown}
        onClick={() => (wide ? setListOpen(!listOpen) : setDrawer(!drawer))}
      >
        <PanelLeft aria-hidden="true" className="size-4" />
      </IconButton>
    </Tooltip>
  );
  const paneToggle = conversationId ? (
    <Tooltip content={paneShown ? "Hide evidence" : "Show evidence"} side="bottom">
      <IconButton
        label={paneShown ? "Hide evidence" : "Show evidence"}
        title=""
        aria-expanded={paneShown}
        onClick={() => (paneShown ? closePane() : setPaneOpen(true))}
        // Over the thread there is nothing to show until a citation is chosen.
        disabled={!wide && !paneShown && side === null}
      >
        <PanelRight aria-hidden="true" className="size-4" />
      </IconButton>
    </Tooltip>
  ) : null;

  return (
    <div ref={root} className="@container relative h-[calc(100dvh-var(--chrome-h))] overflow-hidden bg-canvas">
      <div className="flex h-full min-h-0">
        {listShown && !wide ? (
          <div aria-hidden="true" className="absolute inset-0 z-(--z-rail) bg-scrim" onClick={() => setDrawer(false)} />
        ) : null}
        <div
          hidden={!listShown}
          className={cn(
            "h-full w-72 shrink-0 border-r border-line bg-surface-1",
            "absolute inset-y-0 left-0 z-(--z-drawer) shadow-overlay",
            "@5xl:static @5xl:z-auto @5xl:w-64 @5xl:shadow-none @7xl:w-72",
          )}
        >
          <ConversationList activeId={conversationId} onNavigate={() => setDrawer(false)} />
        </div>
        <section aria-label="Research conversation" className="@container flex h-full min-w-0 flex-1 flex-col">
          {conversationId ? (
            <ChatThread
              key={conversationId}
              conversationId={conversationId}
              activeEvidence={activeEvidence}
              onOpenEvidence={(target) => openSide({ tab: "evidence", target })}
              onOpenReport={(reportId) => openSide({ tab: "report", reportId })}
              listToggle={listToggle}
              paneToggle={paneToggle}
            />
          ) : (
            <NewChat initialCompanyId={initialCompanyId} listToggle={listToggle} />
          )}
        </section>
        {paneShown ? (
          <SidePanel side={side} onClose={closePane} onOpenEvidence={(target) => openSide({ tab: "evidence", target })} />
        ) : null}
      </div>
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

/** The Companies list: names for the comparison table and the export, and
 *  the newest Fiscal year on file when no Company is in scope. */
function useCompanyDirectory() {
  return useQuery({ queryKey: ["companies", ""], queryFn: () => listCompanies(), staleTime: 5 * 60_000 });
}

/** The Fiscal years a scope can be narrowed to, newest first: those the
 *  scoped Companies have Reports for, or -- with no Company chosen -- the
 *  five ending at the newest filing FDI holds. */
function useFiscalYears(scopeIds: readonly string[]): string[] {
  const reports = useQueries({
    queries: scopeIds.map((id) => ({
      queryKey: ["company-reports", id],
      queryFn: () => listCompanyReports(id),
      staleTime: 5 * 60_000,
    })),
  });
  const directory = useCompanyDirectory();
  if (scopeIds.length === 0) {
    return recentFiscalYears((directory.data?.companies ?? []).map((c) => c.latest_fiscal_year));
  }
  return fiscalYearOptions(reports.flatMap((r) => (r.data?.reports ?? []).map((x) => x.fiscal_year)));
}

// --------------------------------------------------------------- new chat

function NewChat({ initialCompanyId, listToggle }: { initialCompanyId: string | null; listToggle: ReactNode }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState("");
  const [scopeIds, setScopeIds] = useState<string[]>(initialCompanyId ? [initialCompanyId] : []);
  const [context, setContext] = useState<ScopeContext>(EMPTY_CONTEXT);
  const [scopeOpen, setScopeOpen] = useState(false);
  const scope = useScopeCompanies(scopeIds);
  const fiscalYears = useFiscalYears(scopeIds);
  const prompts = useMemo(() => suggestedPrompts(fiscalYears), [fiscalYears]);

  const sendOnce = useSendOnce();
  const start = useMutation({
    mutationFn: (text: string) => {
      const sent = messageContext(context);
      const message = { message: text, ...(sent ? { context: sent } : {}) };
      // One key for both, so what is sent again ends in the same Conversation.
      return sendOnce([scopeIds, message], async (key) => {
        const conversation = await createConversation({ company_ids: scopeIds }, key);
        rememberContext(conversation.conversation_id, context);
        await postMessage(conversation.conversation_id, message, key);
        return conversation;
      });
    },
    onSuccess: (conversation) => {
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
      router.push(`/research/${conversation.conversation_id}`);
    },
  });

  const choose = (prompt: SuggestedPrompt) => {
    setDraft(prompt.question);
    setContext(prompt.context);
    // A comparison needs its Companies: the scope opens to choose them.
    if (scopeIds.length < prompt.needsCompanies) setScopeOpen(true);
    else document.getElementById(QUESTION_ID)?.focus();
  };

  return (
    <>
      <div className="flex h-12 shrink-0 items-center px-3">{listToggle}</div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className={cn(COLUMN, "flex min-h-full flex-col justify-center gap-6 pb-16 pt-4")}>
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-fg">
              {scope.length ? `Ask about ${scope.map((c) => c.name).join(", ")}` : "Ask about the filed Reports"}
            </h1>
            <p className="mt-1 max-w-prose text-sm text-fg-muted">
              FDI plans the work, reads the Reports and answers only with figures it has verified against their
              source. Anything it could not verify is listed separately.
            </p>
          </div>
          <div className="flex flex-col gap-2">
            <Composer
              variant="hero"
              autoFocus
              value={draft}
              onChange={setDraft}
              onSend={(text) => start.mutate(text)}
              running={false}
              sending={start.isPending}
              scope={scope}
              onScopeChange={(next) => setScopeIds(next.map((c) => c.company_id))}
              context={context}
              onContextChange={setContext}
              fiscalYears={fiscalYears}
              scopeOpen={scopeOpen}
              onScopeOpenChange={setScopeOpen}
            />
            {start.isError ? <ErrorState compact title="The question was not sent" error={start.error} /> : null}
          </div>
          <PromptCards prompts={prompts} onChoose={choose} />
        </div>
      </div>
    </>
  );
}

// ----------------------------------------------------------------- thread

interface Turn {
  question: Message | null;
  answer: Message | null;
  runId: string | null;
}

/** Questions paired with their replies by run, in thread order. A run that
 *  failed leaves a failure notice; resumed, it answers after all -- and that
 *  answer replaces the notice in the same turn. */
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
      if (turn && (!turn.answer || turn.answer.kind === "failure")) turn.answer = m;
      else turns.push({ question: null, answer: m, runId: m.run_id });
    }
  }
  return turns;
}

function ChatThread({
  conversationId,
  activeEvidence,
  onOpenEvidence,
  onOpenReport,
  listToggle,
  paneToggle,
}: {
  conversationId: string;
  activeEvidence: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
  onOpenReport: (reportId: string) => void;
  listToggle: ReactNode;
  paneToggle: ReactNode;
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
  // A resumed run reopens a feed that had finished.
  const [resumes, setResumes] = useState(0);
  const feed = useConversationEvents(conversationId, runs + resumes * 1000);
  const stream = useMemo(() => streamFromEvents(feed.events), [feed.events]);
  const activities = useMemo(() => activityByRun(feed.events), [feed.events]);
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

  const scopeIds = useMemo(() => conversation.data?.company_ids ?? [], [conversation.data]);
  const scope = useScopeCompanies(scopeIds);
  const fiscalYears = useFiscalYears(scopeIds);
  const [context, setContextState] = useState<ScopeContext>(() => recallContext(conversationId));
  const setContext = (next: ScopeContext) => {
    setContextState(next);
    rememberContext(conversationId, next);
  };
  const rescope = useMutation({
    mutationFn: (ids: string[]) => setConversationScope(conversationId, ids),
    onSuccess: (c) => {
      queryClient.setQueryData(["conversation", conversationId], c);
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
  });

  // Names for the comparison table and the export; and the cited Companies
  // loaded by id, so the Evidence pane can name the one a source belongs to.
  const directory = useCompanyDirectory();
  const cited = useMemo(
    () => [
      ...new Set(
        list.flatMap((m) => messageParts(m).citations.map((c) => c.company_id)).filter((id): id is string => Boolean(id)),
      ),
    ],
    [list],
  );
  const citedCompanies = useScopeCompanies(cited);
  const companyName = (id: string): string | null =>
    directory.data?.companies.find((c) => c.id === id)?.name ??
    [...scope, ...citedCompanies].find((c) => c.company_id === id && c.name !== "…")?.name ??
    null;

  const [draft, setDraft] = useState("");
  const sendOnce = useSendOnce();
  const ask = (text: string) => {
    const sent = messageContext(context);
    const body = { message: text, ...(sent ? { context: sent } : {}) };
    return sendOnce([conversationId, scopeIds, body], (key) => postMessage(conversationId, body, key));
  };
  const send = useMutation({
    mutationFn: ask,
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
  // An Approval, decided inline: the run resumes in place and the feed,
  // still open, carries on in the same reply.
  const decide = useMutation({
    mutationFn: (v: { runId: string; approvalId: string; decision: "approve" | "reject"; note: string }) =>
      decideApproval(v.runId, v.approvalId, v.decision, v.note),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["messages", conversationId] }),
  });
  const resume = useMutation({
    mutationFn: async (runId: string) => {
      const run = await getAgentRun(runId);
      // Resumed already: only the answer that said so was lost.
      if (run.status !== "failed") return run;
      return sendOnce([runId, run.dispatch_version], (key) => resumeAgentRun(runId, key));
    },
    onSuccess: () => {
      setResumes((n) => n + 1);
      void queryClient.invalidateQueries({ queryKey: ["messages", conversationId] });
    },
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
      const body = {
        research_session_id: session.research_session_id,
        kind: "financial_analysis" as const,
        instructions: question ? `Write up the verified answer to: ${question}` : "",
      };
      return sendOnce(body, (key) => generateResearchReport(body, key));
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

  const failedToLoad = conversation.isError || messages.isError;
  const title = conversation.data?.title || "Conversation";

  return (
    <>
      <header className="flex h-12 shrink-0 items-center gap-2 border-b border-line px-3">
        {listToggle}
        {conversation.isPending ? (
          <span aria-busy="true" className="w-64">
            <Skeleton width="100%" />
          </span>
        ) : (
          <h1 className="min-w-0 flex-1 truncate text-base font-semibold text-fg" title={title}>
            {title}
          </h1>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1">{paneToggle}</span>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className={cn(COLUMN, "flex flex-col gap-8 py-6")}>
          {failedToLoad ? (
            <ErrorState
              title="This conversation did not load"
              error={conversation.error ?? messages.error}
              onRetry={() => {
                void conversation.refetch();
                void messages.refetch();
              }}
              retrying={conversation.isRefetching || messages.isRefetching}
            />
          ) : null}
          {messages.isPending ? <ThreadSkeleton /> : null}
          {messages.isSuccess && turns.length === 0 ? (
            <p className="text-sm text-fg-muted">No questions yet. Ask one below.</p>
          ) : null}
          {turns.map((t, i) => {
            const runStream = t.runId ? stream.runs[t.runId] : undefined;
            // A run with no events yet (just queued) still shows it is waiting.
            const activity = t.runId
              ? (activities.get(t.runId) ?? (t === activeTurn ? buildActivity(t.runId, []) : undefined))
              : undefined;
            const question = t.question?.text ?? "";
            const runId = t.runId;
            // Asking again is offered once the run is over.
            const retry = question && !activeTurn ? () => send.mutate(question) : undefined;
            const failed = activity?.phase === "failed" || activity?.phase === "cancelled";
            return (
              <div className="flex flex-col gap-4" key={t.question?.message_id ?? t.answer?.message_id ?? i}>
                {t.question ? <UserMessage message={t.question} /> : null}
                <AssistantMessage
                  answer={t.answer}
                  stream={runStream}
                  activity={
                    activity && runId ? (
                      <ActivityBlock
                        activity={activity}
                        actions={{
                          onDecide: (approvalId, decision, note) =>
                            decide.mutate({ runId, approvalId, decision, note }),
                          deciding:
                            decide.isPending && decide.variables?.runId === runId
                              ? decide.variables.approvalId
                              : null,
                          decideError:
                            decide.isError && decide.variables?.runId === runId
                              ? (decide.error as Error).message
                              : null,
                          onRetry: retry,
                          onResume: () => resume.mutate(runId),
                          resuming: resume.isPending && resume.variables === runId,
                          resumeError:
                            resume.isError && resume.variables === runId ? (resume.error as Error).message : null,
                        }}
                      />
                    ) : null
                  }
                  activeEvidence={activeEvidence}
                  onOpenEvidence={onOpenEvidence}
                  onReply={(text) => send.mutate(text)}
                  actions={{
                    onCopy: (text) => void navigator.clipboard?.writeText(text),
                    // A failed run's Retry is beside Resume, with its plan.
                    onRetry: failed ? undefined : retry,
                    onOpenReport: () => report.mutate(question),
                    openingReport: report.isPending && report.variables === question,
                    question,
                    companyName,
                  }}
                />
              </div>
            );
          })}
          {feed.problem ? (
            <p role="alert" className="text-xs text-fg-muted">
              {feed.problem}
            </p>
          ) : null}
          {report.isError ? <ErrorState compact title="The report was not started" error={report.error} /> : null}
          <div ref={end} />
        </div>
      </div>
      <div className="shrink-0 pb-4">
        <div className={cn(COLUMN, "flex flex-col gap-2")}>
          {send.isError ? <ErrorState compact title="The question was not sent" error={send.error} /> : null}
          {stop.isError ? <ErrorState compact title="The run was not stopped" error={stop.error} /> : null}
          {rescope.isError ? <ErrorState compact title="The scope was not changed" error={rescope.error} /> : null}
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
            context={context}
            onContextChange={setContext}
            fiscalYears={fiscalYears}
            placeholder="Ask a follow-up"
          />
        </div>
      </div>
    </>
  );
}

function ThreadSkeleton() {
  return (
    <div aria-busy="true" className="flex flex-col gap-6">
      <span className="sr-only">Loading the conversation</span>
      <div className="ml-auto w-1/2">
        <Skeleton height="2.25rem" />
      </div>
      <div className="flex flex-col gap-2">
        <Skeleton height="2.25rem" />
        <Skeleton width="92%" />
        <Skeleton width="97%" />
        <Skeleton width="60%" />
      </div>
    </div>
  );
}

// ------------------------------------------------------------------- side

/** The third pane: the Evidence a citation opens, or a Research report.
 *  Beside the thread when there is room; over it otherwise. */
function SidePanel({
  side,
  onClose,
  onOpenEvidence,
}: {
  side: Side | null;
  onClose: () => void;
  onOpenEvidence: (target: EvidenceTarget) => void;
}) {
  return (
    <SidePane title={side?.tab === "report" ? "Research report" : "Evidence"} onClose={onClose}>
      {side?.tab === "report" ? (
        <ReportPreview reportId={side.reportId} activeEvidence={null} onOpenEvidence={onOpenEvidence} />
      ) : (
        <EvidencePanel target={side?.target ?? null} />
      )}
    </SidePane>
  );
}
