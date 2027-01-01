"use client";

/** Start an Extraction run from the schema screen (#87): pick Companies and
 *  their filings (grouped by Company, then Fiscal year), pick what to run --
 *  the latest published version by default, an earlier one, or the current
 *  draft as a clearly labelled dry run -- see what it will read and cost
 *  (`POST /extractions/plan`), then confirm. */

import { useMutation, useQueries, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import type { ExtractionPlan, ExtractionSchemaSummary } from "@/lib/api/schema";
import {
  listCompanies,
  listCompanyReports,
  listSchemaVersions,
  planExtraction,
  startExtraction,
} from "@/lib/api/v1client";
import { filingsByYear, serverMessage } from "@/lib/extraction";
import { useSendOnce } from "@/lib/sendOnce";
import { Button, ErrorState, Search, Select, Skeleton, StatusPill } from "@/components/ui";
import { Check } from "@/components/schemas/controls";

export const DRAFT = "draft";
export const LATEST = "latest";

/** What a run panel starts on: the latest published version (whatever it is
 *  when the run starts), else -- an unpublished schema of the caller's own --
 *  the draft. */
export function defaultRunTarget(schema: ExtractionSchemaSummary): string {
  if (schema.latest_version !== null) return LATEST;
  return schema.owned_by_me ? DRAFT : "";
}

export function RunPanel({
  schema,
  companyId,
  onStarted,
}: {
  schema: ExtractionSchemaSummary;
  /** Preselect this Company (the link from a Company page). */
  companyId?: string | null;
  onStarted: (runId: string) => void;
}) {
  const versions = useQuery({ queryKey: ["schema-versions", schema.id], queryFn: () => listSchemaVersions(schema.id) });
  const companies = useQuery({ queryKey: ["companies", ""], queryFn: () => listCompanies() });
  const [target, setTarget] = useState<string>(() => defaultRunTarget(schema));
  const [picked, setPicked] = useState<string[]>(companyId ? [companyId] : []);
  const [query, setQuery] = useState("");
  const [filings, setFilings] = useState<string[]>([]);
  const [plan, setPlan] = useState<ExtractionPlan | null>(null);

  const reports = useQueries({
    queries: picked.map((id) => ({
      queryKey: ["company-reports", id],
      queryFn: () => listCompanyReports(id),
    })),
  });
  const draft = target === DRAFT;
  const canDraft = schema.owned_by_me;
  const latest = versions.data?.versions[0]?.version ?? schema.latest_version;
  const versionOptions = [
    ...(latest !== null ? [{ value: LATEST, label: `Latest published (v${latest})` }] : []),
    ...(versions.data?.versions ?? []).slice(1).map((v) => ({ value: String(v.version), label: `v${v.version}` })),
    ...(canDraft ? [{ value: DRAFT, label: "Current draft (dry run)" }] : []),
  ];
  if (target === LATEST && latest === null && canDraft) setTarget(DRAFT);

  const allCompanies = useMemo(() => companies.data?.companies ?? [], [companies.data]);
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return allCompanies.filter((c) => !q || c.name.toLowerCase().includes(q) || c.cin.toLowerCase().includes(q) || picked.includes(c.id));
  }, [allCompanies, query, picked]);

  const body = {
    schema_id: schema.id,
    version: draft || target === "" || target === LATEST ? null : Number(target),
    use_draft: draft,
    report_ids: filings,
    field_ids: null,
    force_field_ids: [],
  };
  const reset = () => setPlan(null);
  const planning = useMutation({ mutationFn: () => planExtraction(body), onSuccess: setPlan });
  const sendOnce = useSendOnce();
  const starting = useMutation({
    // The request says "the draft" or "the latest", not which that is now.
    mutationFn: () => sendOnce([body, draft ? schema.draft.revision : latest], (key) => startExtraction(body, key)),
    onSuccess: (accepted) => {
      setPlan(null);
      onStarted(accepted.run_id);
    },
  });

  const toggleCompany = (id: string, on: boolean) => {
    reset();
    setPicked((p) => (on ? [...p, id] : p.filter((x) => x !== id)));
    if (!on) {
      const idx = picked.indexOf(id);
      const gone = new Set((reports[idx]?.data?.reports ?? []).map((r) => r.doc_id));
      setFilings((f) => f.filter((d) => !gone.has(d)));
    }
  };
  const toggleFiling = (docId: string, on: boolean) => {
    reset();
    setFilings((f) => (on ? [...f, docId] : f.filter((x) => x !== docId)));
  };

  const extracting = plan?.cells.filter((c) => c.action === "extract") ?? [];
  const reasons = extracting.reduce<Record<string, number>>((acc, c) => ({ ...acc, [c.reason]: (acc[c.reason] ?? 0) + 1 }), {});
  const error = (planning.error ?? starting.error) as Error | null;

  const reused = plan?.cells.filter((c) => c.action === "reuse").length ?? 0;
  return (
    <section aria-label="Run extraction" className="flex flex-col gap-4 rounded-lg border border-line bg-surface-1 p-4">
      <div className="flex flex-wrap items-start gap-x-6 gap-y-3">
        <div className="w-72 max-w-full">
          <Select label="Run" value={target} options={versionOptions}
            onChange={(e) => { reset(); setTarget(e.target.value); }}
            hint={draft ? undefined : "Values a published version reads are FDI's values once reviewed."} />
        </div>
        {draft ? (
          <p role="note" data-testid="draft-run-note" className="max-w-prose flex-1 rounded-md border border-line bg-surface-2 px-3 py-2 text-sm text-fg-muted">
            <StatusPill tone="warning">Dry run</StatusPill>{" "}
            Runs the draft as it is now (frozen into the run). Its values are shown on the run only: they are never used
            as FDI&apos;s values and cannot be reviewed. Publish the draft to make them count.
          </p>
        ) : null}
      </div>

      <div className="grid grid-cols-[minmax(14rem,20rem)_minmax(0,1fr)] gap-4">
        <fieldset className="m-0 min-w-0 border-0 p-0">
          <legend className="mb-1.5 p-0 text-xs font-medium text-fg-muted">Companies</legend>
          <Search label="Find a Company" placeholder="Find by name or CIN" value={query} onChange={setQuery} />
          <ul className="mt-2 flex max-h-64 flex-col gap-1 overflow-y-auto rounded-md border border-line p-2">
            {companies.isPending ? <li><Skeleton /></li> : null}
            {shown.map((c) => (
              <li key={c.id}>
                <Check checked={picked.includes(c.id)} onChange={(e) => toggleCompany(c.id, e.target.checked)}>{c.name}</Check>
              </li>
            ))}
            {companies.isSuccess && shown.length === 0 ? <li className="text-sm text-fg-muted">No Company matches.</li> : null}
            {companies.isError ? <li className="text-sm text-negative" role="alert">Companies did not load.</li> : null}
          </ul>
        </fieldset>

        <fieldset className="m-0 min-w-0 border-0 p-0">
          <legend className="mb-1.5 p-0 text-xs font-medium text-fg-muted">Filings</legend>
          <div className="flex max-h-80 min-h-24 flex-col gap-3 overflow-y-auto rounded-md border border-line p-3">
            {picked.length === 0 ? <p className="text-sm text-fg-muted">Pick a Company to see its filings.</p> : null}
            {picked.map((id, i) => {
              const company = allCompanies.find((c) => c.id === id);
              const groups = filingsByYear(reports[i]?.data?.reports ?? []);
              return (
                <div key={id} role="group" aria-label={`Filings of ${company?.name ?? id}`}>
                  <p className="text-sm font-medium text-fg">{company?.name ?? "Company"}</p>
                  {reports[i]?.isPending ? <Skeleton width="40%" /> : null}
                  {reports[i]?.isError ? <p role="alert" className="text-xs text-negative">Its filings did not load. Untick and tick the Company to try again.</p> : null}
                  {reports[i]?.isSuccess && groups.length === 0 ? (
                    <p className="text-xs text-fg-muted">No filing is ready to extract from yet.</p>
                  ) : null}
                  {groups.map((g) => (
                    <div key={g.year} className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1">
                      <span className="tabular w-28 shrink-0 text-xs text-fg-muted">{g.year}</span>
                      {g.reports.map((r) => (
                        <Check key={r.doc_id} checked={filings.includes(r.doc_id)} onChange={(e) => toggleFiling(r.doc_id, e.target.checked)}
                          aria-label={`${company?.name ?? ""} ${g.year} ${r.report_type ?? ""} ${r.doc_key ?? ""}`.replace(/\s+/g, " ").trim()}>
                          {sentence((r.report_type ?? "report").replace(/_/g, " "))}{(r.version ?? 1) > 1 ? ` (v${r.version})` : ""}
                        </Check>
                      ))}
                    </div>
                  ))}
                </div>
              );
            })}
          </div>
        </fieldset>
      </div>

      {plan ? (
        <div role="status" aria-label="Plan" className="rounded-md border border-line bg-surface-2 px-3 py-2 text-sm text-fg">
          {plan.is_draft ? <><StatusPill tone="warning">Dry run</StatusPill>{" "}</> : null}
          <span className="tabular font-semibold">{plan.to_extract}</span> value{plan.to_extract === 1 ? "" : "s"} will be read (and cost);{" "}
          <span className="tabular">{reused}</span> reused at no cost.
          {Object.keys(reasons).length ? (
            <ul className="mt-1 list-disc pl-5 text-xs text-fg-muted">
              {Object.entries(reasons).map(([reason, n]) => (
                <li key={reason}>{n} {REASON[reason] ?? reason.replace(/_/g, " ")}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {error ? <ErrorState compact title={planning.error ? "The check did not run" : "The run did not start"} error={serverMessage(error)} /> : null}
      <div className="flex flex-wrap items-center justify-end gap-3 border-t border-line pt-3">
        <span className="tabular mr-auto text-xs text-fg-muted">
          {filings.length} filing{filings.length === 1 ? "" : "s"} selected
        </span>
        <Button disabled={filings.length === 0 || target === "" || planning.isPending} onClick={() => planning.mutate()}>
          {planning.isPending ? "Checking" : "Check what it will read"}
        </Button>
        <Button variant="primary" disabled={!plan || starting.isPending} onClick={() => starting.mutate()}>
          {starting.isPending ? "Starting" : draft ? "Start dry run" : "Start run"}
        </Button>
      </div>
    </section>
  );
}

const sentence = (text: string) => (text ? text[0].toUpperCase() + text.slice(1) : text);

/** Why a value will be read (`fdi.modules.extraction.domain.plan`): anything but
 *  "missing" means a value exists and is stale. */
const REASON: Record<string, string> = {
  missing: "never read before",
  previously_failed: "failed last time",
  definition_changed: "stale: the Field's definition changed",
  prompt_changed: "stale: the extraction prompt changed",
  retrieval_changed: "stale: retrieval changed",
  model_changed: "stale: the model changed",
  forced: "forced to read again",
};
