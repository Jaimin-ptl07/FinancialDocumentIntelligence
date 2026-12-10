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
import { filingsByYear } from "@/lib/extraction";
import { Badge, Button, Input, Select } from "@/components/ui";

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
  const starting = useMutation({
    mutationFn: () => startExtraction(body),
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

  return (
    <section aria-label="Run extraction" className="sheet-flat" style={{ padding: "var(--sp-4)" }}>
      <div className="flex items-end" style={{ gap: "var(--sp-4)", flexWrap: "wrap" }}>
        <div style={{ minWidth: "16rem" }}>
          <Select label="Run" value={target} options={versionOptions}
            onChange={(e) => { reset(); setTarget(e.target.value); }}
            hint={draft ? undefined : "Values a published version reads are FDI's values once reviewed."} />
        </div>
        {draft ? (
          <p role="note" data-testid="draft-run-note" style={{ fontSize: "var(--text-sm)", maxWidth: "44rem", margin: 0 }}>
            <Badge>Dry run</Badge>{" "}
            Runs the draft as it is now (frozen into the run). Its values are shown on the run only: they are never used
            as FDI&apos;s values and cannot be reviewed. Publish the draft to make them count.
          </p>
        ) : null}
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "minmax(14rem, 22rem) 1fr", gap: "var(--sp-4)", marginTop: "var(--sp-4)" }}>
        <fieldset style={{ minWidth: 0 }}>
          <legend className="eyebrow">Companies</legend>
          <Input label="Find a Company" hideLabel placeholder="Find by name or CIN" value={query}
            onChange={(e) => setQuery(e.target.value)} />
          <ul style={{ maxHeight: "16rem", overflow: "auto", marginTop: "var(--sp-2)" }}>
            {shown.map((c) => (
              <li key={c.id}>
                <label className="flex items-center" style={{ gap: "var(--sp-2)", fontSize: "var(--text-sm)", padding: "2px 0" }}>
                  <input type="checkbox" checked={picked.includes(c.id)} onChange={(e) => toggleCompany(c.id, e.target.checked)} />
                  {c.name}
                </label>
              </li>
            ))}
            {companies.isSuccess && shown.length === 0 ? (
              <li style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>No Company matches.</li>
            ) : null}
          </ul>
        </fieldset>

        <fieldset style={{ minWidth: 0 }}>
          <legend className="eyebrow">Filings</legend>
          {picked.length === 0 ? (
            <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>Pick a Company to see its filings.</p>
          ) : null}
          {picked.map((id, i) => {
            const company = allCompanies.find((c) => c.id === id);
            const groups = filingsByYear(reports[i]?.data?.reports ?? []);
            return (
              <div key={id} role="group" aria-label={`Filings of ${company?.name ?? id}`} style={{ marginBottom: "var(--sp-3)" }}>
                <div style={{ fontWeight: 600, fontSize: "var(--text-sm)" }}>{company?.name ?? "…"}</div>
                {reports[i]?.isSuccess && groups.length === 0 ? (
                  <p style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>No filing is ready to extract from yet.</p>
                ) : null}
                {groups.map((g) => (
                  <div key={g.year} className="flex items-baseline" style={{ gap: "var(--sp-3)", flexWrap: "wrap", paddingLeft: "var(--sp-3)" }}>
                    <span className="data" style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", minWidth: "7rem" }}>{g.year}</span>
                    {g.reports.map((r) => (
                      <label key={r.doc_id} className="flex items-center" style={{ gap: 4, fontSize: "var(--text-xs)" }}>
                        <input type="checkbox" checked={filings.includes(r.doc_id)} onChange={(e) => toggleFiling(r.doc_id, e.target.checked)}
                          aria-label={`${company?.name ?? ""} ${g.year} ${r.report_type ?? ""} ${r.doc_key ?? ""}`.replace(/\s+/g, " ").trim()} />
                        {(r.report_type ?? "report").replace(/_/g, " ")}{(r.version ?? 1) > 1 ? ` (v${r.version})` : ""}
                      </label>
                    ))}
                  </div>
                ))}
              </div>
            );
          })}
        </fieldset>
      </div>

      <div className="flex items-center" style={{ gap: "var(--sp-2)", marginTop: "var(--sp-3)" }}>
        <Button disabled={filings.length === 0 || target === "" || planning.isPending} onClick={() => planning.mutate()}>
          {planning.isPending ? "Checking" : "Check what it will read"}
        </Button>
        <Button variant="primary" disabled={!plan || starting.isPending} onClick={() => starting.mutate()}>
          {starting.isPending ? "Starting" : draft ? "Start dry run" : "Start run"}
        </Button>
        <span style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
          {filings.length} filing{filings.length === 1 ? "" : "s"} selected
        </span>
      </div>
      {plan ? (
        <div role="status" aria-label="Plan" style={{ marginTop: "var(--sp-2)", fontSize: "var(--text-sm)" }}>
          {plan.is_draft ? <><Badge>Dry run</Badge>{" "}</> : null}
          <strong>{plan.to_extract}</strong> value{plan.to_extract === 1 ? "" : "s"} will be read (and cost);{" "}
          {plan.cells.filter((c) => c.action === "reuse").length} reused at no cost.
          {Object.keys(reasons).length ? (
            <ul style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
              {Object.entries(reasons).map(([reason, n]) => (
                <li key={reason}>{n} {REASON[reason] ?? reason.replace(/_/g, " ")}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {error ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{error.message}</p> : null}
    </section>
  );
}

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
