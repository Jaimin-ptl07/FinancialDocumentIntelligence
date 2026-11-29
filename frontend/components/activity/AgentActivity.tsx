"use client";

/** Agent activity (S9, #38; design §12): the Invitee's runs -- active,
 *  completed and failed -- with what each was asked, its status, tokens,
 *  tool calls, duration and whether it had to be resumed. Open a run for
 *  its specialists, tool events, cost and retry history. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";

import { listAgentRuns } from "@/lib/api/v1client";
import { PageHeader } from "@/components/shell/PageHeader";

const FILTERS = [
  { id: "active", label: "Active", statuses: ["queued", "running", "awaiting_approval"] },
  { id: "completed", label: "Completed", statuses: ["completed", "completed_partial"] },
  { id: "failed", label: "Failed", statuses: ["failed", "cancelled"] },
  { id: "all", label: "All", statuses: [] },
] as const;

const ACTIVE = new Set(["queued", "running", "awaiting_approval"]);

export function duration(start: string | null | undefined, end: string | null | undefined): string {
  if (!start) return "—";
  const ms = (end ? Date.parse(end) : Date.now()) - Date.parse(start);
  if (!Number.isFinite(ms) || ms < 0) return "—";
  const s = Math.round(ms / 1000);
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`;
}

export function AgentActivity() {
  const search = useSearchParams();
  const router = useRouter();
  const filter = FILTERS.find((f) => f.id === search.get("show")) ?? FILTERS[3];
  const companyId = search.get("company");
  const runs = useQuery({
    queryKey: ["agent-runs", { companyId, limit: 200 }],
    queryFn: () => listAgentRuns({ companyId: companyId ?? undefined, limit: 200 }),
    refetchInterval: (q) => ((q.state.data?.runs ?? []).some((r) => ACTIVE.has(r.status)) ? 5_000 : false),
  });
  const list = (runs.data?.runs ?? []).filter(
    (r) => filter.statuses.length === 0 || (filter.statuses as readonly string[]).includes(r.status),
  );
  const go = (show: string) => {
    const params = new URLSearchParams(search.toString());
    params.set("show", show);
    router.push(`/activity?${params.toString()}`);
  };

  return (
    <>
      <PageHeader eyebrow="Agent runs" title="Agent activity"
        lede="Every investigation you started: what it was asked, how it ran, and what it spent." />
      <div style={{ padding: "var(--sp-6) var(--sp-8)" }}>
        <div role="group" aria-label="Show runs" className="flex" style={{ gap: "var(--sp-1)" }}>
          {FILTERS.map((f) => (
            <button key={f.id} type="button" aria-pressed={filter.id === f.id}
              className={filter.id === f.id ? "btn btn-primary" : "btn"} onClick={() => go(f.id)}>
              {f.label}
            </button>
          ))}
          {companyId ? (
            <Link href="/activity" className="btn" style={{ marginLeft: "auto" }}>Every Company</Link>
          ) : null}
        </div>
        {runs.isError ? <p role="alert" style={{ marginTop: "var(--sp-3)" }}>{(runs.error as Error).message}</p> : null}
        <table className="ledger-table sheet" style={{ marginTop: "var(--sp-4)" }}>
          <caption className="sr-only">Agent runs</caption>
          <thead>
            <tr>
              <th scope="col">Asked</th>
              <th scope="col">Status</th>
              <th scope="col">Kind</th>
              <th scope="col" className="num">Tool calls</th>
              <th scope="col" className="num">Tokens</th>
              <th scope="col" className="num">Duration</th>
              <th scope="col">Retries</th>
              <th scope="col">Started</th>
            </tr>
          </thead>
          <tbody>
            {list.map((r) => (
              <tr key={r.run_id}>
                <td style={{ maxWidth: "40ch" }}>
                  <Link href={`/activity/${r.run_id}`} style={{ fontWeight: 500 }}>
                    {r.request.length > 120 ? `${r.request.slice(0, 120)}…` : r.request}
                  </Link>
                </td>
                <td style={{ textDecoration: r.status === "failed" ? "line-through" : undefined, whiteSpace: "nowrap" }}>
                  {r.status.replace(/_/g, " ")}
                  {r.stop_reason ? <span style={{ display: "block", fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>{r.stop_reason.replace(/_/g, " ")}</span> : null}
                </td>
                <td style={{ fontSize: "var(--text-xs)" }}>{(r.intent ?? r.graph).replace(/_/g, " ")}</td>
                <td className="num data">{r.tool_calls}</td>
                <td className="num data">{(r.input_tokens + r.output_tokens).toLocaleString("en-IN")}</td>
                <td className="num data">{duration(r.started_at, r.finished_at)}</td>
                <td style={{ fontSize: "var(--text-xs)" }}>{r.dispatch_version > 1 ? `Resumed ${r.dispatch_version - 1}×` : "—"}</td>
                <td className="data" style={{ fontSize: "var(--text-xs)", whiteSpace: "nowrap" }}>{new Date(r.created_at).toLocaleString()}</td>
              </tr>
            ))}
            {runs.isSuccess && list.length === 0 ? (
              <tr><td colSpan={8} style={{ color: "var(--ink-soft)" }}>No runs here.</td></tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </>
  );
}
