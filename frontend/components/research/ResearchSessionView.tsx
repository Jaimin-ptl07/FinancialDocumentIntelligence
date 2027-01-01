"use client";

/** A saved Research session (S9, #38; restyled for ADR-0028): its Findings
 *  and the Claims they rest on, the Metric and comparison results it saved,
 *  and its Research reports -- reopened later and continued, the same way a
 *  Conversation's memory carries forward. Evidence opens in the same pane
 *  as on the Research screen. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PanelRight } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import type { Claim } from "@/lib/api/schema";
import {
  getResearchSession,
  getSessionResults,
  listFindings,
  listSessionEvidence,
  postSessionMessage,
  updateResearchSession,
} from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { formatFiscalYear } from "@/lib/format";
import { useEvidencePaneOpen } from "@/lib/researchPrefs";
import { useSendOnce } from "@/lib/sendOnce";
import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { ResearchReports } from "@/components/reports/ResearchReports";
import {
  Button,
  EmptyState,
  ErrorState,
  IconButton,
  Input,
  PageTitle,
  Skeleton,
  StatusPill,
  Tabs,
  Tooltip,
  buttonClass,
  cn,
} from "@/components/ui";
import { SidePane, useEscapeToClose, useWide } from "./SidePane";
import { StatusMark } from "./StatusMark";

type View = "findings" | "reports";

export function ResearchSessionView({ sessionId }: { sessionId: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const session = useQuery({ queryKey: ["research-session", sessionId], queryFn: () => getResearchSession(sessionId) });
  const findings = useQuery({ queryKey: ["findings", sessionId], queryFn: () => listFindings(sessionId) });
  const evidence = useQuery({ queryKey: ["session-evidence", sessionId], queryFn: () => listSessionEvidence(sessionId) });
  const results = useQuery({ queryKey: ["session-results", sessionId], queryFn: () => getSessionResults(sessionId) });
  const [view, setView] = useState<View>("findings");
  const [target, setTarget] = useState<EvidenceTarget | null>(null);
  const [paneOpen, setPaneOpen] = useEvidencePaneOpen();
  const [question, setQuestion] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const wide = useWide(root);
  const paneShown = paneOpen && (wide || target !== null);
  const open = (t: EvidenceTarget) => {
    setTarget(t);
    setPaneOpen(true);
  };
  const closePane = () => {
    setTarget(null);
    setPaneOpen(false);
  };
  useEscapeToClose(paneShown, closePane);

  const snapshots = new Map((evidence.data?.evidence ?? []).map((e) => [e.evidence_id, e]));
  const targetFor = (id: string, claim: Claim): EvidenceTarget => {
    const s = snapshots.get(id);
    return { evidence_id: id, doc_id: s?.doc_id ?? null, page: s?.page ?? null, label: claim.text, value: claim.value };
  };

  const sendOnce = useSendOnce();
  const proceed = useMutation({
    mutationFn: () => {
      const body = { message: question.trim() };
      return sendOnce(body, (key) => postSessionMessage(sessionId, body, key));
    },
    onSuccess: (posted) => router.push(`/research/${posted.conversation_id}`),
  });
  const archive = useMutation({
    mutationFn: (status: "active" | "archived") => updateResearchSession(sessionId, { status }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["research-session", sessionId] }),
  });

  const s = session.data;
  const list = findings.data?.findings ?? [];

  return (
    <div ref={root} className="@container relative h-[calc(100dvh-var(--chrome-h))] overflow-hidden bg-canvas">
      <div className="flex h-full min-h-0">
        <div className="min-w-0 flex-1 overflow-y-auto">
          <div className="mx-auto flex w-full max-w-4xl flex-col gap-6 p-6 lg:p-8">
            {session.isError ? (
              <ErrorState
                title="This research session did not load"
                error={session.error}
                onRetry={() => void session.refetch()}
                retrying={session.isRefetching}
              />
            ) : (
              <PageTitle
                title={
                  s ? (
                    <span className="flex flex-wrap items-center gap-3">
                      {s.title}
                      {s.status === "archived" ? <StatusPill tone="neutral">Archived</StatusPill> : null}
                    </span>
                  ) : (
                    <span aria-busy="true" className="block w-72">
                      <Skeleton />
                    </span>
                  )
                }
                description={s?.description || "A saved line of research: its findings, calculations and reports."}
                actions={
                  <>
                    {s?.conversation_id ? (
                      <Link className={buttonClass("secondary")} href={`/research/${s.conversation_id}`}>
                        Open conversation
                      </Link>
                    ) : null}
                    {s?.company_id ? (
                      <Link className={buttonClass("secondary")} href={`/companies/${s.company_id}`}>
                        Open company
                      </Link>
                    ) : null}
                    {s ? (
                      <Button
                        busy={archive.isPending}
                        onClick={() => archive.mutate(s.status === "archived" ? "active" : "archived")}
                      >
                        {s.status === "archived" ? "Reopen" : "Archive"}
                      </Button>
                    ) : null}
                    <Tooltip content={paneShown ? "Hide evidence" : "Show evidence"} side="bottom">
                      <IconButton
                        label={paneShown ? "Hide evidence" : "Show evidence"}
                        title=""
                        aria-expanded={paneShown}
                        disabled={!wide && !paneShown && target === null}
                        onClick={() => (paneShown ? closePane() : setPaneOpen(true))}
                      >
                        <PanelRight aria-hidden="true" className="size-4" />
                      </IconButton>
                    </Tooltip>
                  </>
                }
              />
            )}
            {archive.isError ? <ErrorState compact title="The session was not changed" error={archive.error} /> : null}

            <form
              aria-label="Continue the research"
              className="flex flex-col gap-2 rounded-md border border-line bg-surface-1 p-3"
              onSubmit={(e) => {
                e.preventDefault();
                if (question.trim()) proceed.mutate();
              }}
            >
              <label htmlFor="continue" className="text-sm font-medium text-fg">
                Continue the research
              </label>
              <div className="flex gap-2">
                <Input
                  id="continue"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  placeholder="Ask a follow-up that builds on these findings"
                />
                <Button variant="primary" type="submit" disabled={!question.trim()} busy={proceed.isPending}>
                  Continue
                </Button>
              </div>
              {proceed.isError ? <ErrorState compact title="The question was not sent" error={proceed.error} /> : null}
            </form>

            <Tabs
              label="Research session"
              value={view}
              onChange={(id) => setView(id as View)}
              items={[
                { id: "findings", label: "Findings" },
                { id: "reports", label: "Research reports" },
              ]}
              renderPanel={(id) =>
                id === "findings" ? (
                  <div className="flex flex-col gap-6 pt-4">
                    {findings.isPending ? (
                      <div aria-busy="true" className="flex flex-col gap-3">
                        <Skeleton height="5rem" />
                        <Skeleton height="5rem" />
                      </div>
                    ) : null}
                    {findings.isError ? (
                      <ErrorState
                        title="The findings did not load"
                        error={findings.error}
                        onRetry={() => void findings.refetch()}
                        retrying={findings.isRefetching}
                      />
                    ) : null}
                    {list.length > 0 ? (
                      <ul className="flex flex-col gap-3">
                        {list.map((f) => (
                          <li key={f.finding_id} className="rounded-md border border-line bg-surface-1 p-4">
                            <div className="flex items-start justify-between gap-3">
                              <h3 className="text-base font-semibold text-fg">{f.title}</h3>
                              <StatusMark status={f.status} />
                            </div>
                            {f.description ? <p className="mt-1 text-sm text-fg-muted">{f.description}</p> : null}
                            <ul className="mt-3 flex flex-col">
                              {(f.claims as unknown as Claim[]).map((c) => (
                                <li
                                  key={c.claim_id}
                                  className="flex items-start gap-3 border-t border-line py-2 text-sm first:border-t-0"
                                >
                                  <span className="min-w-0 flex-1 text-fg">{c.text}</span>
                                  <span className="flex shrink-0 flex-wrap items-center justify-end gap-2">
                                    {c.evidence_ids?.slice(0, 3).map((id) => {
                                      const page = snapshots.get(id)?.page ?? null;
                                      return (
                                        <button
                                          key={id}
                                          type="button"
                                          aria-label={`Show the source for “${c.text}”${page != null ? ` on page ${page}` : ""}`}
                                          aria-pressed={target?.evidence_id === id}
                                          onClick={() => open(targetFor(id, c))}
                                          className={cn(
                                            "focus-ring transition-ui tabular cursor-pointer rounded-sm px-1 text-xs font-medium text-accent hover:bg-accent-subtle",
                                            target?.evidence_id === id && "bg-accent-subtle",
                                          )}
                                        >
                                          {page != null ? `Page ${page}` : "Source"}
                                        </button>
                                      );
                                    })}
                                    <StatusMark status={c.status} />
                                  </span>
                                </li>
                              ))}
                            </ul>
                          </li>
                        ))}
                      </ul>
                    ) : null}
                    {findings.isSuccess && list.length === 0 ? (
                      <EmptyState
                        title="No findings saved yet"
                        description="Findings are saved as FDI verifies claims for this session. Ask a follow-up above to add to it."
                      />
                    ) : null}
                    <SavedResults results={results.data} />
                  </div>
                ) : (
                  <div className="pt-4">
                    <ResearchReports
                      sessionId={sessionId}
                      companyId={s?.company_id ?? undefined}
                      onOpenEvidence={open}
                      activeEvidence={target?.evidence_id ?? null}
                    />
                  </div>
                )
              }
            />
          </div>
        </div>
        {paneShown ? (
          <SidePane title="Evidence" onClose={closePane}>
            <EvidencePanel target={target} companyId={s?.company_id ?? null} />
          </SidePane>
        ) : null}
      </div>
    </div>
  );
}

const TH = "bg-surface-2 px-3 py-2 text-left text-xs font-medium text-fg-muted";
const TD = "border-t border-line px-3 py-2 align-top";

function SavedResults({ results }: { results: Awaited<ReturnType<typeof getSessionResults>> | undefined }) {
  if (!results || (results.analytics.length === 0 && results.comparisons.length === 0)) return null;
  return (
    <section aria-label="Saved results" className="flex flex-col gap-3">
      <h2 className="text-base font-semibold text-fg">Saved calculations</h2>
      {results.analytics.length > 0 ? (
        <div className="overflow-x-auto rounded-md border border-line bg-surface-1">
          <table className="w-full border-collapse text-sm">
            <thead>
              <tr>
                <th scope="col" className={TH}>Metric</th>
                <th scope="col" className={TH}>Fiscal year</th>
                <th scope="col" className={cn(TH, "text-right")}>Value</th>
                <th scope="col" className={TH}>Formula</th>
                <th scope="col" className={TH}>Notes</th>
              </tr>
            </thead>
            <tbody>
              {results.analytics.map((a) => (
                <tr key={a.analytics_result_id}>
                  <td className={cn(TD, "text-fg")}>{a.metric.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase())}</td>
                  <td className={cn(TD, "tabular whitespace-nowrap text-fg-muted")}>
                    {[formatFiscalYear(a.fiscal_year), a.basis].filter(Boolean).join(", ")}
                  </td>
                  <td className={cn(TD, "tabular text-right font-medium text-fg")}>{a.value ?? "Not available"}</td>
                  <td className={cn(TD, "font-mono text-xs text-fg-muted")}>{a.formula}</td>
                  <td className={cn(TD, "text-xs text-fg-muted")}>{[...a.reasons, ...a.warnings].join("; ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {results.comparisons.length > 0 ? (
        <ul className="flex flex-col gap-2">
          {results.comparisons.map((c) => (
            <li key={c.comparison_result_id} className="flex flex-wrap items-center gap-2 text-sm text-fg">
              <span className="font-medium">{c.measure.replace(/_/g, " ").replace(/^./, (x) => x.toUpperCase())}</span>
              <span className="text-fg-muted">across {c.mode === "companies" ? "companies" : "fiscal years"}</span>
              {c.comparable ? (
                <StatusPill tone="positive">Comparable</StatusPill>
              ) : (
                <>
                  <StatusPill tone="warning">Not comparable</StatusPill>
                  <span className="text-xs text-fg-muted">{c.reasons.join("; ")}</span>
                </>
              )}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
