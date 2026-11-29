"use client";

/** The extraction workspace (S9, #38; design §12): the schema and its
 *  Fields on the left, results (Reports × Fields) in the centre, the PDF
 *  with Evidence on the right. An Invitee sees which values will cost
 *  before starting a run, watches it, and reviews doubtful values in place
 *  -- accept or correct, with the value as read always still visible. */

import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import type { CompanyReport, ExtractedValue, ExtractionPlan, ResultTable, SchemaField } from "@/lib/api/schema";
import {
  getExtractionRun,
  getLatestVersion,
  getReportValues,
  listCompanyReports,
  listSchemas,
  planExtraction,
  startExtraction,
} from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { statusOf, valueTarget } from "@/lib/extraction";
import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { Panels } from "@/components/shell/Panels";
import { defaultSchema } from "@/components/companies/CompanyReports";
import { ValueCell } from "./ValueCell";

const TERMINAL = new Set(["succeeded", "partial", "failed"]);

export function ExtractionWorkspace({ companyId }: { companyId: string }) {
  const schemas = useQuery({ queryKey: ["extraction-schemas"], queryFn: listSchemas });
  const published = (schemas.data?.schemas ?? []).filter((s) => s.latest_version !== null);
  const [schemaId, setSchemaId] = useState<string | null>(null);
  const schema = published.find((s) => s.id === schemaId) ?? defaultSchema(published);
  const version = useQuery({
    queryKey: ["schema-latest", schema?.id],
    queryFn: () => getLatestVersion(schema!.id),
    enabled: Boolean(schema),
  });
  const reports = useQuery({ queryKey: ["company-reports", companyId], queryFn: () => listCompanyReports(companyId) });
  const ready = (reports.data?.reports ?? []).filter((r) => r.processing_status === "ready");
  const tables = useQueries({
    queries: ready.map((r) => ({
      queryKey: ["report-values", r.doc_id, schema?.id],
      queryFn: () => getReportValues(r.doc_id, schema!.id),
      enabled: Boolean(schema),
    })),
  });

  const [panel, setPanel] = useState("results");
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);
  const [onlyReview, setOnlyReview] = useState(false);
  const fields = version.data?.fields ?? [];

  const open = (t: EvidenceTarget) => {
    setEvidence(t);
    setPanel("evidence");
  };

  return (
    <Panels
      label="Extraction workspace"
      active={panel}
      onActivate={setPanel}
      panels={[
        {
          id: "schema",
          label: "Schema",
          width: "narrow",
          content: (
            <div style={{ overflowY: "auto", padding: "var(--sp-4)" }}>
              <label className="eyebrow" htmlFor="schema-pick">Extraction schema</label>
              <select id="schema-pick" className="input" value={schema?.id ?? ""} onChange={(e) => setSchemaId(e.target.value)} style={{ marginTop: 2 }}>
                {published.map((s) => (
                  <option key={s.id} value={s.id}>{s.name} (v{s.latest_version})</option>
                ))}
              </select>
              {schema ? (
                <Link href={`/schemas/${schema.id}`} className="btn" style={{ marginTop: "var(--sp-2)" }}>
                  {schema.owned_by_me ? "Edit its draft" : "Open in the schema builder"}
                </Link>
              ) : (
                <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)", marginTop: "var(--sp-2)" }}>
                  No published schema yet. <Link href="/schemas" style={{ textDecoration: "underline" }}>Build one</Link>.
                </p>
              )}
              <h2 className="eyebrow" style={{ marginTop: "var(--sp-5)" }}>Fields ({fields.length})</h2>
              <ul style={{ marginTop: "var(--sp-1)" }}>
                {fields.map((f) => (
                  <li key={f.field_id} style={{ padding: "var(--sp-1) 0", borderBottom: "1px solid var(--rule-soft)" }}>
                    <div style={{ fontSize: "var(--text-sm)", fontWeight: 500 }}>{f.name}</div>
                    <div style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>
                      {f.data_type}{f.unit ? ` · ${f.unit}` : ""}{f.origin === "derived" ? " · derived" : ""}{f.required ? " · required" : ""}
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          ),
        },
        {
          id: "results",
          label: "Results",
          content: (
            <div style={{ overflow: "auto", padding: "var(--sp-4)", minHeight: 0 }}>
              {schema ? (
                <RunLauncher
                  schemaId={schema.id}
                  version={version.data?.version ?? null}
                  reports={ready}
                  fields={fields}
                />
              ) : null}
              <label className="flex items-center" style={{ gap: "var(--sp-2)", fontSize: "var(--text-xs)", margin: "var(--sp-3) 0" }}>
                <input type="checkbox" checked={onlyReview} onChange={(e) => setOnlyReview(e.target.checked)} />
                Show only values waiting for review
              </label>
              <ResultsGrid
                reports={ready}
                tables={tables.map((t) => t.data)}
                fields={fields}
                onlyReview={onlyReview}
                activeKey={evidence?.label ?? null}
                onOpen={open}
              />
            </div>
          ),
        },
        {
          id: "evidence",
          label: "PDF & Evidence",
          width: "wide",
          content: <EvidencePanel target={evidence} companyId={companyId} onClose={evidence ? () => setEvidence(null) : undefined} />,
        },
      ]}
    />
  );
}

function ResultsGrid({
  reports,
  tables,
  fields,
  onlyReview,
  activeKey,
  onOpen,
}: {
  reports: CompanyReport[];
  tables: (ResultTable | undefined)[];
  fields: SchemaField[];
  onlyReview: boolean;
  activeKey: string | null;
  onOpen: (t: EvidenceTarget) => void;
}) {
  const byReport = useMemo(() => {
    const map = new Map<string, Map<string, ExtractedValue>>();
    reports.forEach((r, i) => {
      const row = tables[i]?.rows.find((x) => x.doc_id === r.doc_id) ?? tables[i]?.rows[0];
      map.set(r.doc_id, new Map((row?.values ?? []).map((v) => [v.field_id, v])));
    });
    return map;
  }, [reports, tables]);
  const shown = onlyReview
    ? fields.filter((f) => reports.some((r) => statusOf(byReport.get(r.doc_id)?.get(f.field_id)?.status ?? "").review))
    : fields;

  if (reports.length === 0) {
    return <p style={{ color: "var(--ink-soft)", fontSize: "var(--text-sm)" }}>No Report of this Company is ready to extract from yet.</p>;
  }
  return (
    <table className="ledger-table sheet">
      <caption className="sr-only">Extracted values: Fields by Report</caption>
      <thead>
        <tr>
          <th scope="col">Field</th>
          {reports.map((r) => (
            <th key={r.doc_id} scope="col" className="num">{r.fiscal_year ?? r.doc_key ?? r.doc_id}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {shown.map((f) => (
          <tr key={f.field_id}>
            <th scope="row" style={{ textTransform: "none", letterSpacing: 0, fontFamily: "inherit", fontSize: "var(--text-sm)", color: "var(--ink)" }}>{f.name}</th>
            {reports.map((r) => {
              const value = byReport.get(r.doc_id)?.get(f.field_id);
              const label = `${f.name}, ${r.fiscal_year ?? r.doc_key}`;
              const target = value ? valueTarget(r.doc_id, value, label) : null;
              return (
                <td key={r.doc_id} className="num">
                  {value ? (
                    <ValueCell value={value} docId={r.doc_id} label={label} target={target}
                      active={activeKey === label} onOpen={onOpen} />
                  ) : (
                    <span style={{ color: "var(--ink-faint)" }}>…</span>
                  )}
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Choose Reports and Fields, see what will cost before starting, then
 *  watch the run. */
function RunLauncher({
  schemaId,
  version,
  reports,
  fields,
}: {
  schemaId: string;
  version: number | null;
  reports: CompanyReport[];
  fields: SchemaField[];
}) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<string[] | null>(null);
  const [pickedFields, setPickedFields] = useState<string[] | null>(null);
  const reportIds = picked ?? reports.map((r) => r.doc_id);
  const fieldIds = pickedFields;
  const [plan, setPlan] = useState<ExtractionPlan | null>(null);
  const [runId, setRunId] = useState<string | null>(null);

  const body = { schema_id: schemaId, version, report_ids: reportIds, field_ids: fieldIds, force_field_ids: [] };
  const planning = useMutation({ mutationFn: () => planExtraction(body), onSuccess: setPlan });
  const starting = useMutation({
    mutationFn: () => startExtraction(body),
    onSuccess: (accepted) => setRunId(accepted.run_id),
  });
  const run = useQuery({
    queryKey: ["extraction-run", runId],
    queryFn: () => getExtractionRun(runId!),
    enabled: Boolean(runId),
    refetchInterval: (q) => (q.state.data && TERMINAL.has(q.state.data.status) ? false : 2_000),
  });
  const finished = Boolean(run.data && TERMINAL.has(run.data.status));
  // A finished run changed the grid: read it again, once.
  useEffect(() => {
    if (finished) void queryClient.invalidateQueries({ queryKey: ["report-values"] });
  }, [finished, queryClient]);

  const extracting = plan?.cells.filter((c) => c.action === "extract") ?? [];
  const reasons = extracting.reduce<Record<string, number>>((acc, c) => ({ ...acc, [c.reason]: (acc[c.reason] ?? 0) + 1 }), {});

  return (
    <section aria-label="Extraction run" className="sheet-flat" style={{ padding: "var(--sp-3) var(--sp-4)" }}>
      <div className="flex items-center justify-between">
        <h2 className="eyebrow">Extraction run</h2>
        <button type="button" className="btn" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Close" : "Start an extraction"}
        </button>
      </div>
      {open ? (
        <div style={{ marginTop: "var(--sp-3)" }}>
          <fieldset>
            <legend className="eyebrow">Reports</legend>
            <div className="flex" style={{ gap: "var(--sp-3)", flexWrap: "wrap", marginTop: 2 }}>
              {reports.map((r) => (
                <label key={r.doc_id} className="flex items-center" style={{ gap: 4, fontSize: "var(--text-xs)" }}>
                  <input type="checkbox" checked={reportIds.includes(r.doc_id)}
                    onChange={(e) => {
                      setPlan(null);
                      setPicked(e.target.checked ? [...reportIds, r.doc_id] : reportIds.filter((x) => x !== r.doc_id));
                    }} />
                  {r.fiscal_year ?? r.doc_key}
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset style={{ marginTop: "var(--sp-2)" }}>
            <legend className="eyebrow">Fields</legend>
            <label className="flex items-center" style={{ gap: 4, fontSize: "var(--text-xs)", marginTop: 2 }}>
              <input type="checkbox" checked={fieldIds === null} onChange={(e) => {
                setPlan(null);
                setPickedFields(e.target.checked ? null : []);
              }} />
              Every Field
            </label>
            {fieldIds !== null ? (
              <div className="flex" style={{ gap: "var(--sp-3)", flexWrap: "wrap", marginTop: 2 }}>
                {fields.map((f) => (
                  <label key={f.field_id} className="flex items-center" style={{ gap: 4, fontSize: "var(--text-xs)" }}>
                    <input type="checkbox" checked={fieldIds.includes(f.field_id)} onChange={(e) => {
                      setPlan(null);
                      setPickedFields(e.target.checked ? [...fieldIds, f.field_id] : fieldIds.filter((x) => x !== f.field_id));
                    }} />
                    {f.name}
                  </label>
                ))}
              </div>
            ) : null}
          </fieldset>
          <div className="flex items-center" style={{ gap: "var(--sp-2)", marginTop: "var(--sp-3)" }}>
            <button type="button" className="btn" disabled={reportIds.length === 0 || planning.isPending} onClick={() => planning.mutate()}>
              {planning.isPending ? "Checking" : "Check what it will cost"}
            </button>
            <button type="button" className="btn btn-primary" disabled={!plan || starting.isPending || Boolean(runId && !finished)}
              onClick={() => starting.mutate()}>
              {starting.isPending ? "Starting" : "Start"}
            </button>
          </div>
          {plan ? (
            <div role="status" style={{ marginTop: "var(--sp-2)", fontSize: "var(--text-sm)" }}>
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
          {planning.isError || starting.isError ? (
            <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{((planning.error ?? starting.error) as Error).message}</p>
          ) : null}
        </div>
      ) : null}
      {run.data ? (
        <div role="status" aria-live="polite" style={{ marginTop: "var(--sp-2)", fontSize: "var(--text-sm)" }}>
          Run {run.data.status.replace(/_/g, " ")}
          {Object.keys(run.data.counts ?? {}).length ? ` — ${Object.entries(run.data.counts).map(([k, v]) => `${v} ${k.replace(/_/g, " ")}`).join(", ")}` : ""}
          <ul style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>
            {run.data.reports.map((r) => (
              <li key={r.doc_id}>{reports.find((x) => x.doc_id === r.doc_id)?.fiscal_year ?? r.doc_id}: {r.status}{r.error ? ` — ${r.error}` : ""}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

/** Why a value will be read (`fdi.core.extraction_plan`): anything but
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
