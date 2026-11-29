"use client";

/** The AI research workspace (S9, #38; design §12): Conversations and saved
 *  Research sessions on the left, the Conversation in the middle, and on the
 *  right the execution timeline and the Evidence panel -- research without
 *  switching screens. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";

import { type Message, messageParts } from "@/lib/api/schema";
import {
  cancelAgentRun,
  createConversation,
  createResearchSession,
  decideApproval,
  getAgentRun,
  getConversation,
  listConversations,
  listMessages,
  listResearchSessions,
  postMessage,
} from "@/lib/api/v1client";
import { useConversationEvents } from "@/lib/useEventFeed";
import { pendingApprovals, buildTimeline } from "@/lib/timeline";
import { EvidencePanel, type EvidenceTarget } from "@/components/evidence/EvidencePanel";
import { Panels } from "@/components/shell/Panels";
import { AnswerView, citationTarget } from "./AnswerView";
import { Timeline } from "./Timeline";

const ACTIVE = new Set(["queued", "running", "awaiting_approval"]);

/** Where a Conversation opens: under its Company's Research tab when the
 *  workspace is scoped to one, else the global research workspace. */
export const conversationHref = (conversationId: string, companyId: string | null) =>
  companyId
    ? `/companies/${companyId}/research?conversation=${conversationId}`
    : `/research/${conversationId}`;

export function ResearchWorkspace({
  conversationId,
  companyId,
}: {
  conversationId: string | null;
  /** Inside a Company: new Conversations are about it. */
  companyId?: string | null;
}) {
  const [panel, setPanel] = useState("conversation");
  const [side, setSide] = useState<"timeline" | "evidence" | "sources">("timeline");
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);

  const openEvidence = (target: EvidenceTarget) => {
    setEvidence(target);
    setSide("evidence");
    setPanel("sources");
  };

  return (
    <Panels
      label="Research workspace"
      active={panel}
      onActivate={setPanel}
      panels={[
        {
          id: "threads",
          label: "Conversations",
          width: "narrow",
          content: <Threads activeId={conversationId} companyId={companyId ?? null} />,
        },
        {
          id: "conversation",
          label: "Conversation",
          content: conversationId ? (
            <ConversationPane
              key={conversationId}
              conversationId={conversationId}
              activeEvidence={evidence?.evidence_id ?? null}
              onOpenEvidence={openEvidence}
              onShowTimeline={() => {
                setSide("timeline");
              }}
            />
          ) : (
            <NewConversation companyId={companyId ?? null} />
          ),
        },
        {
          id: "sources",
          label: "Timeline & Evidence",
          width: "wide",
          content: (
            <SourcesPane
              conversationId={conversationId}
              side={side}
              onSide={setSide}
              evidence={evidence}
              onOpenEvidence={openEvidence}
              onCloseEvidence={() => setEvidence(null)}
              companyId={companyId ?? null}
            />
          ),
        },
      ]}
    />
  );
}

// ------------------------------------------------------------------ threads

function Threads({ activeId, companyId }: { activeId: string | null; companyId: string | null }) {
  const conversations = useQuery({ queryKey: ["conversations"], queryFn: () => listConversations() });
  const sessions = useQuery({
    queryKey: ["research-sessions", companyId],
    queryFn: () => listResearchSessions(companyId ?? undefined),
  });
  const list = (conversations.data?.conversations ?? []).filter(
    (c) => !companyId || c.company_id === companyId,
  );
  const base = companyId ? `/companies/${companyId}/research` : "/research";

  return (
    <nav aria-label="Conversations and Research sessions" style={{ overflowY: "auto", minHeight: 0 }}>
      <div style={{ padding: "var(--sp-3) var(--sp-4)" }}>
        <Link href={base} className="btn btn-primary" style={{ width: "100%", justifyContent: "center" }}>
          New conversation
        </Link>
      </div>
      <h2 className="eyebrow" style={{ padding: "var(--sp-2) var(--sp-4)" }}>
        Conversations
      </h2>
      {conversations.isError ? (
        <p role="alert" style={{ padding: "0 var(--sp-4)", fontSize: "var(--text-xs)" }}>
          {(conversations.error as Error).message}
        </p>
      ) : null}
      <ul>
        {list.map((c) => (
          <li key={c.conversation_id}>
            <Link
              href={conversationHref(c.conversation_id, companyId)}
              aria-current={c.conversation_id === activeId ? "page" : undefined}
              style={{
                display: "block",
                padding: "var(--sp-2) var(--sp-4)",
                fontSize: "var(--text-sm)",
                fontWeight: c.conversation_id === activeId ? 600 : 400,
                background: c.conversation_id === activeId ? "var(--leaf-2)" : undefined,
                boxShadow: c.conversation_id === activeId ? "inset 2px 0 0 0 var(--ink)" : undefined,
              }}
            >
              {c.title || "Untitled conversation"}
              <span className="data" style={{ display: "block", fontSize: "var(--text-2xs)", color: "var(--ink-faint)" }}>
                {c.messages} messages · {new Date(c.updated_at).toLocaleDateString()}
              </span>
            </Link>
          </li>
        ))}
        {conversations.isSuccess && list.length === 0 ? (
          <li style={{ padding: "0 var(--sp-4)", fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
            No conversations yet.
          </li>
        ) : null}
      </ul>
      <h2 className="eyebrow" style={{ padding: "var(--sp-4) var(--sp-4) var(--sp-2)" }}>
        Research sessions
      </h2>
      <ul>
        {(sessions.data?.sessions ?? []).map((s) => (
          <li key={s.research_session_id}>
            <Link
              href={`/research/sessions/${s.research_session_id}`}
              style={{ display: "block", padding: "var(--sp-2) var(--sp-4)", fontSize: "var(--text-sm)" }}
            >
              {s.title}
              <span className="data" style={{ display: "block", fontSize: "var(--text-2xs)", color: "var(--ink-faint)" }}>
                {s.status} · {new Date(s.updated_at).toLocaleDateString()}
              </span>
            </Link>
          </li>
        ))}
        {sessions.isSuccess && (sessions.data?.sessions ?? []).length === 0 ? (
          <li style={{ padding: "0 var(--sp-4)", fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
            Save a Conversation as a Research session to keep its Findings.
          </li>
        ) : null}
      </ul>
    </nav>
  );
}

// --------------------------------------------------------- new conversation

function NewConversation({ companyId }: { companyId: string | null }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [question, setQuestion] = useState("");
  const start = useMutation({
    mutationFn: async (text: string) => {
      const conversation = await createConversation({
        title: text.slice(0, 80),
        company_id: companyId,
      });
      await postMessage(conversation.conversation_id, { message: text });
      return conversation;
    },
    onSuccess: (conversation) => {
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
      router.push(conversationHref(conversation.conversation_id, companyId));
    },
  });

  return (
    <div style={{ padding: "var(--sp-8)", maxWidth: "64ch" }}>
      <h2 className="display" style={{ fontSize: "var(--text-lg)" }}>
        Ask about {companyId ? "this Company" : "a Company"}
      </h2>
      <p style={{ color: "var(--ink-soft)", fontSize: "var(--text-sm)", marginTop: "var(--sp-2)" }}>
        FDI plans the investigation, reads the Reports, and answers only with figures it has
        verified against their Evidence. You can watch it work in the timeline.
      </p>
      <Composer
        value={question}
        onChange={setQuestion}
        busy={start.isPending}
        onSubmit={() => start.mutate(question.trim())}
        placeholder={
          companyId
            ? "e.g. Why did operating margin decline in FY2025-26?"
            : "e.g. How did Reliance Industries' revenue change over the last three years?"
        }
      />
      {start.isError ? (
        <p role="alert" style={{ marginTop: "var(--sp-2)", fontSize: "var(--text-sm)" }}>
          {(start.error as Error).message}
        </p>
      ) : null}
    </div>
  );
}

function Composer({
  value,
  onChange,
  onSubmit,
  busy,
  placeholder,
  label = "Ask",
}: {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  busy: boolean;
  placeholder?: string;
  label?: string;
}) {
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (value.trim() && !busy) onSubmit();
      }}
      style={{ marginTop: "var(--sp-4)" }}
    >
      <label className="eyebrow" htmlFor="question">
        Your question
      </label>
      <textarea
        id="question"
        className="input"
        rows={3}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
            e.preventDefault();
            if (value.trim() && !busy) onSubmit();
          }
        }}
        style={{ marginTop: "var(--sp-1)", resize: "vertical" }}
      />
      <div className="flex items-center justify-between" style={{ marginTop: "var(--sp-2)" }}>
        <span style={{ fontSize: "var(--text-2xs)", color: "var(--ink-faint)" }}>Ctrl+Enter to send</span>
        <button type="submit" className="btn btn-primary" disabled={!value.trim() || busy}>
          {busy ? "Sending" : label}
        </button>
      </div>
    </form>
  );
}

// ------------------------------------------------------------- conversation

function ConversationPane({
  conversationId,
  activeEvidence,
  onOpenEvidence,
  onShowTimeline,
}: {
  conversationId: string;
  activeEvidence: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
  onShowTimeline: () => void;
}) {
  const queryClient = useQueryClient();
  const conversation = useQuery({
    queryKey: ["conversation", conversationId],
    queryFn: () => getConversation(conversationId),
  });
  const messages = useQuery({
    queryKey: ["messages", conversationId],
    queryFn: () => listMessages(conversationId),
    // While a run is open, its answer arrives as a new message.
    refetchInterval: (q) =>
      (q.state.data?.messages ?? []).some((m) => m.role === "user" && ACTIVE.has(m.run_status ?? ""))
        ? 3_000
        : false,
  });
  const list = useMemo(() => messages.data?.messages ?? [], [messages.data]);
  const activeRun = [...list].reverse().find((m) => m.role === "user" && ACTIVE.has(m.run_status ?? ""));

  const [draft, setDraft] = useState("");
  const send = useMutation({
    mutationFn: (text: string) => postMessage(conversationId, { message: text }),
    onSuccess: () => {
      setDraft("");
      onShowTimeline();
      void queryClient.invalidateQueries({ queryKey: ["messages", conversationId] });
    },
  });
  const cancel = useMutation({
    mutationFn: (runId: string) => cancelAgentRun(runId),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["messages", conversationId] }),
  });

  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end" });
  }, [list.length]);

  return (
    <div className="flex flex-col" style={{ minHeight: 0, height: "100%" }}>
      <header
        className="flex items-center justify-between"
        style={{ padding: "var(--sp-3) var(--sp-5)", borderBottom: "1px solid var(--rule-soft)", gap: "var(--sp-3)" }}
      >
        <h2 style={{ fontSize: "var(--text-md)", fontWeight: 600, minWidth: 0 }}>
          {conversation.data?.title || "Conversation"}
        </h2>
        <SaveAsSession conversationId={conversationId} title={conversation.data?.title ?? ""}
          companyId={conversation.data?.company_id ?? null} />
      </header>
      <div style={{ flex: 1, overflowY: "auto", padding: "var(--sp-4) var(--sp-5)", minHeight: 0 }}>
        {messages.isError ? (
          <p role="alert">{(messages.error as Error).message}</p>
        ) : null}
        {list.map((m) => (
          <MessageBlock
            key={m.message_id}
            message={m}
            activeEvidence={activeEvidence}
            onOpenEvidence={onOpenEvidence}
            onReply={(text) => send.mutate(text)}
            replying={send.isPending}
          />
        ))}
        {activeRun ? (
          <div
            role="status"
            className="flex items-center justify-between"
            style={{
              gap: "var(--sp-3)",
              padding: "var(--sp-3)",
              border: "1px solid var(--rule)",
              borderRadius: "var(--radius)",
              marginTop: "var(--sp-3)",
              fontSize: "var(--text-sm)",
            }}
          >
            <span>
              {activeRun.run_status === "awaiting_approval"
                ? "Waiting for your approval — see the timeline."
                : "Investigating — follow it in the timeline."}
            </span>
            <button
              type="button"
              className="btn"
              disabled={cancel.isPending}
              onClick={() => activeRun.run_id && cancel.mutate(activeRun.run_id)}
            >
              {cancel.isPending ? "Cancelling" : "Cancel"}
            </button>
          </div>
        ) : null}
        <div ref={end} />
      </div>
      <div style={{ padding: "0 var(--sp-5) var(--sp-4)", borderTop: "1px solid var(--rule-soft)" }}>
        <Composer
          value={draft}
          onChange={setDraft}
          busy={send.isPending || Boolean(activeRun)}
          onSubmit={() => send.mutate(draft.trim())}
          placeholder="Ask a follow-up. FDI builds on what it has already verified."
        />
        {send.isError ? (
          <p role="alert" style={{ fontSize: "var(--text-sm)" }}>
            {(send.error as Error).message}
          </p>
        ) : null}
        {cancel.isError ? (
          <p role="alert" style={{ fontSize: "var(--text-sm)" }}>
            {(cancel.error as Error).message}
          </p>
        ) : null}
      </div>
    </div>
  );
}

export function MessageBlock({
  message,
  activeEvidence,
  onOpenEvidence,
  onReply,
  replying,
}: {
  message: Message;
  activeEvidence: string | null;
  onOpenEvidence: (target: EvidenceTarget) => void;
  onReply: (text: string) => void;
  replying: boolean;
}) {
  const [reply, setReply] = useState("");
  if (message.role === "user") {
    return (
      <div style={{ margin: "var(--sp-4) 0 var(--sp-2)" }}>
        <div className="eyebrow">You asked</div>
        <p style={{ fontSize: "var(--text-base)", fontWeight: 600, marginTop: "var(--sp-1)" }}>{message.text}</p>
      </div>
    );
  }
  const { claims, citations, notVerified } = messageParts(message);
  return (
    <article
      aria-label={message.kind === "clarification" ? "A question from FDI" : "FDI's answer"}
      className="sheet-flat"
      style={{ padding: "var(--sp-4)", marginBottom: "var(--sp-3)" }}
    >
      {message.kind === "clarification" ? (
        <>
          <div className="eyebrow">FDI needs to know</div>
          <p style={{ marginTop: "var(--sp-1)", whiteSpace: "pre-wrap" }}>{message.text}</p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (reply.trim()) onReply(reply.trim());
            }}
            className="flex"
            style={{ gap: "var(--sp-2)", marginTop: "var(--sp-3)" }}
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
            <button type="submit" className="btn btn-primary" disabled={!reply.trim() || replying}>
              Answer
            </button>
          </form>
        </>
      ) : message.kind === "answer" ? (
        <AnswerView
          text={message.text}
          claims={claims}
          citations={citations}
          notVerified={notVerified}
          activeEvidence={activeEvidence}
          onOpenEvidence={onOpenEvidence}
        />
      ) : (
        <>
          <div className="eyebrow">{message.kind === "refusal" ? "Out of scope" : "Not answered"}</div>
          <p style={{ marginTop: "var(--sp-1)", whiteSpace: "pre-wrap", color: "var(--ink-soft)" }}>
            {message.text}
          </p>
        </>
      )}
    </article>
  );
}

function SaveAsSession({
  conversationId,
  title,
  companyId,
}: {
  conversationId: string;
  title: string;
  companyId: string | null;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const sessions = useQuery({ queryKey: ["research-sessions", null], queryFn: () => listResearchSessions() });
  const existing = (sessions.data?.sessions ?? []).find((s) => s.conversation_id === conversationId);
  const save = useMutation({
    mutationFn: () =>
      createResearchSession({
        title: title || "Research session",
        description: "",
        company_id: companyId,
        conversation_id: conversationId,
      }),
    onSuccess: (s) => {
      void queryClient.invalidateQueries({ queryKey: ["research-sessions"] });
      router.push(`/research/sessions/${s.research_session_id}`);
    },
  });
  if (existing) {
    return (
      <Link href={`/research/sessions/${existing.research_session_id}`} className="btn">
        Open its Research session
      </Link>
    );
  }
  return (
    <div className="flex items-center" style={{ gap: "var(--sp-2)" }}>
      {save.isError ? (
        <span role="alert" style={{ fontSize: "var(--text-xs)" }}>
          {(save.error as Error).message}
        </span>
      ) : null}
      <button type="button" className="btn" disabled={save.isPending} onClick={() => save.mutate()}>
        {save.isPending ? "Saving" : "Save as Research session"}
      </button>
    </div>
  );
}

// ------------------------------------------------------------------ sources

function SourcesPane({
  conversationId,
  side,
  onSide,
  evidence,
  onOpenEvidence,
  onCloseEvidence,
  companyId,
}: {
  conversationId: string | null;
  side: "timeline" | "evidence" | "sources";
  onSide: (s: "timeline" | "evidence" | "sources") => void;
  evidence: EvidenceTarget | null;
  onOpenEvidence: (t: EvidenceTarget) => void;
  onCloseEvidence: () => void;
  companyId: string | null;
}) {
  return (
    <div className="flex flex-col" style={{ minHeight: 0, height: "100%" }}>
      <div role="group" aria-label="Show" className="flex" style={{ gap: "var(--sp-1)", padding: "var(--sp-2) var(--sp-3)", borderBottom: "1px solid var(--rule-soft)" }}>
        {(["timeline", "evidence", "sources"] as const).map((s) => (
          <button
            key={s}
            type="button"
            aria-pressed={side === s}
            className={side === s ? "btn btn-primary" : "btn"}
            onClick={() => onSide(s)}
          >
            {s === "timeline" ? "Timeline" : s === "evidence" ? "Evidence" : "All sources"}
          </button>
        ))}
      </div>
      <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}>
        {side === "timeline" ? (
          conversationId ? (
            <ConversationTimeline conversationId={conversationId} />
          ) : (
            <p style={{ padding: "var(--sp-4)", fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
              The investigation appears here as it runs.
            </p>
          )
        ) : side === "evidence" ? (
          <EvidencePanel target={evidence} onClose={evidence ? onCloseEvidence : undefined} companyId={companyId} />
        ) : conversationId ? (
          <SourceList conversationId={conversationId} active={evidence?.evidence_id ?? null} onOpen={onOpenEvidence} />
        ) : null}
      </div>
    </div>
  );
}

function ConversationTimeline({ conversationId }: { conversationId: string }) {
  const queryClient = useQueryClient();
  const messages = useQuery({
    queryKey: ["messages", conversationId],
    queryFn: () => listMessages(conversationId),
  });
  // A finished feed closes; a new question reopens it.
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
  return (
    <>
      <Timeline
        events={feed.events}
        status={feed.status}
        approvals={run.data?.approvals ?? []}
        deciding={decide.isPending ? (decide.variables?.approvalId ?? null) : null}
        onDecide={(runId, approvalId, decision) => decide.mutate({ runId, approvalId, decision })}
      />
      {decide.isError ? (
        <p role="alert" style={{ padding: "var(--sp-3) var(--sp-4)", fontSize: "var(--text-xs)" }}>
          {(decide.error as Error).message}
        </p>
      ) : null}
      {feed.problem ? (
        <p role="alert" style={{ padding: "var(--sp-3) var(--sp-4)", fontSize: "var(--text-xs)" }}>
          {feed.problem}
        </p>
      ) : null}
    </>
  );
}

/** Every piece of Evidence the Conversation's answers cite, once. */
function SourceList({
  conversationId,
  active,
  onOpen,
}: {
  conversationId: string;
  active: string | null;
  onOpen: (t: EvidenceTarget) => void;
}) {
  const messages = useQuery({
    queryKey: ["messages", conversationId],
    queryFn: () => listMessages(conversationId),
  });
  const citations = useMemo(() => {
    const seen = new Map<string, ReturnType<typeof messageParts>["citations"][number]>();
    for (const m of messages.data?.messages ?? []) {
      for (const c of messageParts(m).citations) if (!seen.has(c.evidence_id)) seen.set(c.evidence_id, c);
    }
    return [...seen.values()];
  }, [messages.data]);
  if (citations.length === 0) {
    return (
      <p style={{ padding: "var(--sp-4)", fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
        No Evidence is cited yet.
      </p>
    );
  }
  return (
    <ul style={{ overflowY: "auto" }}>
      {citations.map((c) => (
        <li key={c.evidence_id} style={{ borderBottom: "1px solid var(--rule-soft)" }}>
          <button
            type="button"
            onClick={() => onOpen(citationTarget(c))}
            aria-pressed={active === c.evidence_id}
            style={{
              display: "block",
              width: "100%",
              textAlign: "left",
              padding: "var(--sp-2) var(--sp-4)",
              background: active === c.evidence_id ? "var(--leaf-2)" : "transparent",
              cursor: "pointer",
            }}
          >
            <span style={{ fontSize: "var(--text-sm)" }}>
              {[c.row_label, c.column_header].filter(Boolean).join(" · ") || c.section || c.kind}
            </span>
            <span className="data" style={{ display: "block", fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>
              {[c.doc_key ?? c.doc_id, c.fiscal_year, c.basis, c.page ? `p${c.page}` : null]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}
