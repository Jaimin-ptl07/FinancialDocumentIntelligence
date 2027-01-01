/** The `/api/v1` endpoint catalogue (S9, #38). Every shape comes from the
 *  generated types (lib/api/v1.d.ts via ./schema), never a hand-written one,
 *  so a backend change that is not regenerated fails the type check. Calls
 *  ride the same session as every other request (lib/auth: bearer attached,
 *  one silent refresh on a 401). */

import { request } from "../api";
import { ApiError, authorizedFetch, detailOf } from "../auth";
import type { components } from "./v1";
import type * as S from "./schema";

type In = components["schemas"];

const V1 = "/api/v1";

const json = (method: string, body: unknown): RequestInit & { method: string } => ({
  method,
  headers: { "content-type": "application/json" },
  body: JSON.stringify(body),
});

/** For what starts work. `key`: from `useSendOnce` (lib/sendOnce). */
const keyed = (key: string, init: RequestInit & { method: string }) => ({
  ...init,
  headers: { ...(init.headers as Record<string, string>), "idempotency-key": key },
});

const qs = (params: Record<string, string | number | boolean | string[] | null | undefined>) => {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined) continue;
    if (Array.isArray(value)) value.forEach((v) => search.append(key, v));
    else search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
};

const enc = encodeURIComponent;

/** DELETE answering 204: nothing to parse. */
async function remove(path: string): Promise<void> {
  const response = await authorizedFetch(path, { method: "DELETE" });
  if (!response.ok) {
    throw new ApiError(
      `DELETE ${path} failed (${response.status}): ${await detailOf(response)}`,
      response.status,
    );
  }
}

// ------------------------------------------------------------------ Companies

export const listCompanies = (q?: string) =>
  request<{ companies: S.CompanySummary[] }>(`${V1}/companies${qs({ q: q?.trim() || null })}`);

export const getCompany = (companyId: string) =>
  request<S.Company>(`${V1}/companies/${enc(companyId)}`);

/** A Company by hand, with its sector and aliases (UX2). 409 when the CIN or
 *  an alias is taken; nothing is then created. */
export const createCompany = (body: In["CompanyIn"]) =>
  request<S.Company>(`${V1}/companies`, json("POST", body));

/** Rename, correct the CIN, or set the sector (null clears it). */
export const updateCompany = (companyId: string, patch: In["CompanyPatch"]) =>
  request<S.Company>(`${V1}/companies/${enc(companyId)}`, json("PATCH", patch));

export const listCompanyReports = (companyId: string) =>
  request<{ reports: S.CompanyReport[] }>(`${V1}/companies/${enc(companyId)}/reports`);

/** Upload an annual report into a Company and start reading it (UX2). The
 *  same Fiscal year and type again -- or `replaces` -- is the next version of
 *  that Report. */
export function uploadCompanyReport(
  companyId: string,
  file: File,
  options: {
    fiscalYear?: string | null;
    reportType?: string;
    replaces?: string | null;
    /** Admins only: it is read when that Batch runs, and paid for by it. */
    batchId?: string;
  } = {},
) {
  const form = new FormData();
  form.append("file", file);
  if (options.fiscalYear) form.append("fiscal_year", options.fiscalYear);
  if (options.reportType) form.append("report_type", options.reportType);
  if (options.replaces) form.append("replaces", options.replaces);
  if (options.batchId) form.append("batch_id", options.batchId);
  return request<S.CompanyUpload>(`${V1}/companies/${enc(companyId)}/reports`, {
    method: "POST",
    body: form,
  });
}

/** Delete one version of a Report filed under this Company. */
export const deleteCompanyReport = (companyId: string, docId: string) =>
  remove(`${V1}/companies/${enc(companyId)}/reports/${enc(docId)}`);

export const listIdentifiers = (companyId: string) =>
  request<{ identifiers: S.Identifier[] }>(`${V1}/companies/${enc(companyId)}/identifiers`);

/** Every manual change to the Company's record -- who made it and when. */
export const listCompanyChanges = (companyId: string) =>
  request<{ changes: S.ChangeEntry[] }>(`${V1}/companies/${enc(companyId)}/changes`);

// ------------------------------------------------------------------- Reports

export const getReport = (docId: string) =>
  request<S.CompanyReport>(`${V1}/reports/${enc(docId)}`);

export const listAwaitingConfirmation = () =>
  request<{ reports: S.CompanyReport[] }>(`${V1}/reports/awaiting-confirmation`);

export const getProcessing = (docId: string) =>
  request<S.Processing>(`${V1}/reports/${enc(docId)}/processing`);

/** Ask again for what failed or is missing in a Report. `agreed` is the cost
 *  the person was shown and accepted; a dearer Retry is refused (409). */
export const retryProcessing = (docId: string, agreed: S.RetryRequest, key: string) =>
  request<S.Processing>(`${V1}/reports/${enc(docId)}/processing/retry`, keyed(key, json("POST", agreed)));

/** Confirm (same id) or correct (another id) a Report's Company. */
/** `replaces` names the Report already filed for that Company and Fiscal
 *  year; without it the change is refused when there is one (#183). */
export const setReportCompany = (docId: string, companyId: string, replaces?: string) =>
  request<S.CompanyReport>(
    `${V1}/reports/${enc(docId)}/company`,
    json("PUT", { company_id: companyId, replaces } satisfies In["CompanyLinkIn"]),
  );

export const setReportFiscalYear = (docId: string, fiscalYear: string) =>
  request<S.CompanyReport>(
    `${V1}/reports/${enc(docId)}/fiscal-year`,
    json("PUT", { fiscal_year: fiscalYear } satisfies In["FiscalYearIn"]),
  );

// ---------------------------------------------------------------- Workspaces

export const listWorkspaces = () =>
  request<{ workspaces: S.WorkspaceSummary[] }>(`${V1}/workspaces`);

export const getWorkspace = (workspaceId: string) =>
  request<S.Workspace>(`${V1}/workspaces/${enc(workspaceId)}`);

export const createWorkspace = (name: string) =>
  request<S.Workspace>(`${V1}/workspaces`, json("POST", { name } satisfies In["WorkspaceIn"]));

export const addToWorkspace = (workspaceId: string, companyId: string) =>
  request<S.Workspace>(`${V1}/workspaces/${enc(workspaceId)}/companies/${enc(companyId)}`, {
    method: "PUT",
  });

export const removeFromWorkspace = (workspaceId: string, companyId: string) =>
  request<S.Workspace>(`${V1}/workspaces/${enc(workspaceId)}/companies/${enc(companyId)}`, {
    method: "DELETE",
  });

// ------------------------------------------------------- Extraction schemas

export const listSchemas = () =>
  request<{ schemas: S.ExtractionSchemaSummary[] }>(`${V1}/extraction-schemas`);

export const getSchemaSummary = (schemaId: string) =>
  request<S.ExtractionSchemaSummary>(`${V1}/extraction-schemas/${enc(schemaId)}`);

export const createSchema = (body: In["SchemaCreate"]) =>
  request<S.ExtractionSchemaSummary>(`${V1}/extraction-schemas`, json("POST", body));

export const listSchemaVersions = (schemaId: string) =>
  request<{ versions: S.SchemaVersionSummary[] }>(
    `${V1}/extraction-schemas/${enc(schemaId)}/versions`,
  );

export const getLatestVersion = (schemaId: string) =>
  request<S.SchemaVersion>(`${V1}/extraction-schemas/${enc(schemaId)}/versions/latest`);

export const getDraft = (schemaId: string) =>
  request<S.SchemaDraft>(`${V1}/extraction-schemas/${enc(schemaId)}/draft`);

export const addDraftField = (schemaId: string, revision: number, field: S.FieldInput) =>
  request<S.SchemaDraft>(
    `${V1}/extraction-schemas/${enc(schemaId)}/draft/fields`,
    json("POST", { revision, field } satisfies In["FieldCreate"]),
  );

export const updateDraftField = (
  schemaId: string,
  fieldId: string,
  revision: number,
  changes: S.FieldPatch,
) =>
  request<S.SchemaDraft>(
    `${V1}/extraction-schemas/${enc(schemaId)}/draft/fields/${enc(fieldId)}`,
    json("PATCH", { revision, changes } satisfies In["FieldUpdate"]),
  );

export const removeDraftField = (schemaId: string, fieldId: string, revision: number) =>
  request<S.SchemaDraft>(
    `${V1}/extraction-schemas/${enc(schemaId)}/draft/fields/${enc(fieldId)}${qs({ revision })}`,
    { method: "DELETE" },
  );

export const publishDraft = (schemaId: string, revision: number, notes: string) =>
  request<S.SchemaVersion>(
    `${V1}/extraction-schemas/${enc(schemaId)}/draft/publish`,
    json("POST", { revision, notes } satisfies In["PublishIn"]),
  );

/** A copy of a published version (default: the latest) that the caller
 *  owns, recording where it came from (#86). */
export const forkSchema = (schemaId: string, body: In["ForkIn"] = {}) =>
  request<S.ExtractionSchemaSummary>(
    `${V1}/extraction-schemas/${enc(schemaId)}/fork`,
    json("POST", body),
  );

export const getSchemaVersion = (schemaId: string, version: number) =>
  request<S.SchemaVersion>(`${V1}/extraction-schemas/${enc(schemaId)}/versions/${version}`);

/** Replace the whole draft (order included) in one compare-and-set write. */
export const replaceDraft = (schemaId: string, body: In["DraftReplace"]) =>
  request<S.SchemaDraft>(`${V1}/extraction-schemas/${enc(schemaId)}/draft`, json("PUT", body));

/** A dry run: the stored draft, or the Fields about to be saved. */
export const validateDraft = (schemaId: string, body: In["DraftValidateIn"] = {}) =>
  request<S.SchemaValidation>(
    `${V1}/extraction-schemas/${enc(schemaId)}/draft/validate`,
    json("POST", body),
  );

export const restoreVersion = (schemaId: string, version: number, revision: number) =>
  request<S.SchemaDraft>(
    `${V1}/extraction-schemas/${enc(schemaId)}/versions/${version}/restore`,
    json("POST", { revision } satisfies In["RevisionIn"]),
  );

export const discardDraft = (schemaId: string, revision: number) =>
  request<S.SchemaDraft>(
    `${V1}/extraction-schemas/${enc(schemaId)}/draft/discard`,
    json("POST", { revision } satisfies In["RevisionIn"]),
  );

// --------------------------------------------------------------- Extractions

export const planExtraction = (body: In["ExtractionIn"]) =>
  request<S.ExtractionPlan>(`${V1}/extractions/plan`, json("POST", body));

export const startExtraction = (body: In["ExtractionIn"], key: string) =>
  request<S.ExtractionRunAccepted>(`${V1}/extractions`, keyed(key, json("POST", body)));

/** A new run that reads only the Fields `runId` failed to read. Refused
 *  (409) when that run had no failed read. */
export const retryExtraction = (runId: string, key: string) =>
  request<S.ExtractionRunAccepted>(`${V1}/extractions/${enc(runId)}/retry`, keyed(key, { method: "POST" }));

/** The caller's runs, newest first, with summary counts (#87): one schema's,
 *  one published version's, or only draft (`use_draft: true`) runs. */
export const listExtractionRuns = (
  filters: { schema_id?: string; schema_version?: number; use_draft?: boolean; limit?: number } = {},
) =>
  request<{ runs: S.ExtractionRun[] }>(
    `${V1}/extractions${qs({
      schema_id: filters.schema_id ?? null,
      schema_version: filters.schema_version ?? null,
      use_draft: filters.use_draft ?? null,
      limit: filters.limit ?? null,
    })}`,
  );

/** Run A against run B, Field by Field over the Reports both covered. */
export const compareExtractionRuns = (runA: string, runB: string) =>
  request<S.RunComparison>(`${V1}/extractions/compare${qs({ run_a: runA, run_b: runB })}`);

/** A run's results as a file (CSV or XLSX), with the name the API gave it. */
export async function exportExtractionRun(
  runId: string,
  format: "csv" | "xlsx",
): Promise<{ blob: Blob; filename: string }> {
  const path = `${V1}/extractions/${enc(runId)}/export${qs({ format })}`;
  const response = await authorizedFetch(path);
  if (!response.ok) {
    throw new ApiError(`GET ${path} failed (${response.status}): ${await detailOf(response)}`, response.status);
  }
  const disposition = response.headers.get("content-disposition") ?? "";
  const named = /filename="([^"]+)"/.exec(disposition)?.[1];
  return { blob: await response.blob(), filename: named ?? `extraction-${runId}.${format}` };
}

export const getExtractionRun = (runId: string) =>
  request<S.ExtractionRun>(`${V1}/extractions/${enc(runId)}`);

export const getExtractionResults = (runId: string) =>
  request<S.ResultTable>(`${V1}/extractions/${enc(runId)}/results`);

export const getReportValues = (docId: string, schemaId: string, version?: number | null) =>
  request<S.ResultTable>(
    `${V1}/reports/${enc(docId)}/extracted-values${qs({ schema_id: schemaId, version })}`,
  );

export const reviewValue = (readId: string, body: In["ReviewIn"]) =>
  request<In["ValueOut"]>(`${V1}/extracted-values/${enc(readId)}/review`, json("POST", body));

// ----------------------------------------------------------------- Evidence

export const inspectEvidence = (evidenceId: string) =>
  request<S.InspectedEvidence>(`${V1}/evidence/${enc(evidenceId)}`);

// --------------------------------------------------------- Financial facts

export const getFinancialHistory = (
  companyId: string,
  concepts: string[],
  basis: S.Basis,
  fiscalYears?: string[],
) =>
  request<S.History>(
    // The API takes one `concept` (and `fiscal_year`) per value, singular.
    `${V1}/companies/${enc(companyId)}/financial-history${qs({
      concept: concepts,
      basis,
      fiscal_year: fiscalYears && fiscalYears.length ? fiscalYears : null,
    })}`,
  );

export const listMetrics = () => request<S.MetricDefinition[]>(`${V1}/analytics/metrics`);

export const calculateMetric = (body: In["CalculateIn"]) =>
  request<S.Calculation>(`${V1}/analytics/calculate`, json("POST", body));

export const comparePeriods = (body: In["CalculateIn"]) =>
  request<S.Comparison>(`${V1}/analytics/compare-periods`, json("POST", body));

export const compareCompanies = (body: In["CompareCompaniesIn"]) =>
  request<S.Comparison>(`${V1}/analytics/compare-companies`, json("POST", body));

// ---------------------------------------------------------------- Agent runs

export const listAgentRuns = (
  filter: { status?: string; companyId?: string; limit?: number } = {},
) =>
  request<{ runs: S.AgentRunSummary[] }>(
    `${V1}/agent-runs${qs({ status: filter.status, company_id: filter.companyId, limit: filter.limit ?? 50 })}`,
  );

export const getAgentRun = (runId: string) => request<S.AgentRun>(`${V1}/agent-runs/${enc(runId)}`);

export const getAgentTasks = (runId: string) =>
  request<{ tasks: S.AgentTask[] }>(`${V1}/agent-runs/${enc(runId)}/tasks`);

export const runEventsPath = (runId: string) => `${V1}/agent-runs/${enc(runId)}/events`;

export const cancelAgentRun = (runId: string) =>
  request<S.AgentRun>(`${V1}/agent-runs/${enc(runId)}/cancel`, { method: "POST" });

export const resumeAgentRun = (runId: string, key: string) =>
  request<S.AgentRun>(`${V1}/agent-runs/${enc(runId)}/resume`, keyed(key, { method: "POST" }));

/** Approve or reject a run's pending Approval, with an optional note (#85). */
export const decideApproval = (
  runId: string,
  approvalId: string,
  decision: "approve" | "reject",
  note?: string | null,
) =>
  request<S.AgentRun>(
    `${V1}/agent-runs/${enc(runId)}/approvals/${enc(approvalId)}`,
    json("POST", (note?.trim() ? { decision, note: note.trim() } : { decision }) satisfies In["ApprovalDecisionIn"]),
  );

// ------------------------------------------------------------ Conversations

/** Mine, most recently active first: `q` searches titles and messages,
 *  `companyId` keeps those whose scope includes that Company, and
 *  `cursor` (a page's `next_cursor`) continues to older ones. */
export const listConversations = (
  filter: { q?: string; companyId?: string | null; cursor?: string | null; limit?: number } = {},
) =>
  request<S.ConversationList>(
    `${V1}/conversations${qs({
      q: filter.q?.trim() || null,
      company_id: filter.companyId ?? null,
      cursor: filter.cursor ?? null,
      limit: filter.limit,
    })}`,
  );

export const getConversation = (conversationId: string) =>
  request<S.Conversation>(`${V1}/conversations/${enc(conversationId)}`);

export const createConversation = (body: In["ConversationIn"], key: string) =>
  request<S.Conversation>(`${V1}/conversations`, keyed(key, json("POST", body)));

export const updateConversation = (conversationId: string, body: In["ConversationPatchIn"]) =>
  request<S.Conversation>(`${V1}/conversations/${enc(conversationId)}`, json("PATCH", body));

export const renameConversation = (conversationId: string, title: string) =>
  updateConversation(conversationId, { title });

/** The Companies the Conversation's next questions are about (empty: all). */
export const setConversationScope = (conversationId: string, companyIds: string[]) =>
  updateConversation(conversationId, { company_ids: companyIds });

export const deleteConversation = (conversationId: string) =>
  remove(`${V1}/conversations/${enc(conversationId)}`);

export const listMessages = (conversationId: string) =>
  request<{ conversation_id: string; messages: S.Message[] }>(
    `${V1}/conversations/${enc(conversationId)}/messages`,
  );

export const postMessage = (conversationId: string, body: In["MessageIn"], key: string) =>
  request<S.Posted>(`${V1}/conversations/${enc(conversationId)}/messages`, keyed(key, json("POST", body)));

export const conversationEventsPath = (conversationId: string) =>
  `${V1}/conversations/${enc(conversationId)}/events`;

// --------------------------------------------------------- Research sessions

export const listResearchSessions = (companyId?: string) =>
  request<{ sessions: S.ResearchSession[] }>(
    companyId ? `${V1}/companies/${enc(companyId)}/research` : `${V1}/research`,
  );

export const getResearchSession = (sessionId: string) =>
  request<S.ResearchSession>(`${V1}/research/${enc(sessionId)}`);

export const createResearchSession = (body: In["SessionIn"]) =>
  request<S.ResearchSession>(`${V1}/research`, json("POST", body));

export const updateResearchSession = (sessionId: string, body: In["SessionPatch"]) =>
  request<S.ResearchSession>(`${V1}/research/${enc(sessionId)}`, json("PATCH", body));

export const listFindings = (sessionId: string) =>
  request<{ research_session_id: string; findings: S.Finding[] }>(
    `${V1}/research/${enc(sessionId)}/findings`,
  );

export const listSessionEvidence = (sessionId: string) =>
  request<{ research_session_id: string; evidence: S.EvidenceSnapshot[] }>(
    `${V1}/research/${enc(sessionId)}/evidence`,
  );

export const getSessionResults = (sessionId: string) =>
  request<S.SessionResults>(`${V1}/research/${enc(sessionId)}/results`);

export const postSessionMessage = (sessionId: string, body: In["MessageIn"], key: string) =>
  request<S.Posted>(`${V1}/research/${enc(sessionId)}/messages`, keyed(key, json("POST", body)));

// ---------------------------------------------------------- Research reports

export const generateResearchReport = (body: In["ReportIn"], key: string) =>
  request<S.ResearchReportAccepted>(`${V1}/research-reports`, keyed(key, json("POST", body)));

export const listResearchReports = (sessionId?: string) =>
  request<{ reports: S.ResearchReport[] }>(
    `${V1}/research-reports${qs({ research_session_id: sessionId })}`,
  );

export const getResearchReport = (reportId: string) =>
  request<S.ResearchReport>(`${V1}/research-reports/${enc(reportId)}`);

/** The existing presigned-URL download path: the API answers a short-lived
 *  URL to the stored export, and the browser follows it. */
export const exportResearchReport = (reportId: string, format: "markdown" | "html") =>
  request<S.ResearchReportExport>(
    `${V1}/research-reports/${enc(reportId)}/export${qs({ format })}`,
  );

// ----------------------------------------------------------------- Audit log

/** Newest first. `params` are the API's own (see lib/audit `apiParams`);
 *  `cursor` (a page's `next_cursor`) continues to older events. */
export const listAuditEvents = (
  params: Record<string, string>,
  page: { cursor?: string | null; limit?: number } = {},
) =>
  request<S.AuditEventList>(
    `${V1}/audit-events${qs({ ...params, cursor: page.cursor ?? null, limit: page.limit })}`,
  );

export const getAuditEvent = (eventId: string) =>
  request<S.AuditEventDetail>(`${V1}/audit-events/${enc(eventId)}`);

/** The filtered log as CSV, and whether the API cut it short
 *  (`X-Audit-Truncated`: more than its export limit matched). */
export async function exportAuditEvents(
  params: Record<string, string>,
): Promise<{ blob: Blob; truncated: boolean; filename: string }> {
  const path = `${V1}/audit-events/export${qs({ ...params, format: "csv" })}`;
  const response = await authorizedFetch(path);
  if (!response.ok) {
    throw new ApiError(`GET ${path} failed (${response.status}): ${await detailOf(response)}`, response.status);
  }
  return {
    blob: await response.blob(),
    truncated: response.headers.get("x-audit-truncated") === "true",
    filename: "audit-events.csv",
  };
}

export const getSchemaVersionDiff = (schemaId: string, version: number, against: number) =>
  request<S.VersionDiff>(
    `${V1}/extraction-schemas/${enc(schemaId)}/versions/${version}/diff${qs({ against })}`,
  );

// ------------------------------------------- Prompt & model registry (admin)

/** What the registry screen needs to know about this deployment. Admins
 *  only: anyone else gets a 403, which is how the app knows to hide the
 *  section (see lib/llmRegistry `useRegistryAccess`). */
export const getRegistryContext = () =>
  request<S.RegistryContext>(`${V1}/admin/llm-registry/context`);

/** Every Operation: its live prompt(s) and model config, its drafts with
 *  where each stands at the gate, and whether it is review-only. */
export const listRegistryOperations = () =>
  request<S.RegistryOperation[]>(`${V1}/admin/llm-registry/operations`);

/** A prompt: its history, live and draft text, and the draft's unified
 *  line diff against live (computed by the server). */
export const getRegistryPrompt = (name: string) =>
  request<S.RegistryPromptDetail>(`${V1}/admin/llm-registry/prompts/${enc(name)}`);

/** Any one version of a prompt with its text: what "start a draft from an
 *  earlier version" loads into the editor. */
export const getRegistryPromptVersion = (name: string, version: number) =>
  request<S.RegistryPromptVersion>(`${V1}/admin/llm-registry/prompts/${enc(name)}/versions/${version}`);

/** The refusal a registry write can meet, in the server's own words: a 409's
 *  `detail` string (prod, a draft from code holding the slot, a stale
 *  transition), or a 422's validation messages. The ApiError's message is
 *  just that text, so the screen can show it beside the control. */
async function refusal(response: Response): Promise<ApiError> {
  let text = response.statusText;
  let problem: unknown;
  try {
    const body = (await response.json()) as { detail?: unknown };
    problem = body;
    if (typeof body.detail === "string") text = body.detail;
    else if (body.detail && typeof body.detail === "object" && "message" in body.detail
      && typeof (body.detail as { message: unknown }).message === "string") {
      // A model config the server's own checks refused: {message, problems}.
      text = (body.detail as { message: string }).message;
    }
    else if (Array.isArray(body.detail)) {
      const messages = body.detail
        .map((d) => (d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : null))
        .filter((m): m is string => Boolean(m));
      if (messages.length > 0) text = messages.join("; ");
    }
  } catch {
    /* not JSON: the status text stands */
  }
  return new ApiError(text, response.status, problem);
}

/** Create the prompt's draft, or replace the text of the one the screen holds. */
export async function saveRegistryPromptDraft(name: string, body: S.RegistryPromptDraftIn): Promise<S.RegistryPromptVersion> {
  const response = await authorizedFetch(`${V1}/admin/llm-registry/prompts/${enc(name)}/draft`, json("PUT", body));
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as S.RegistryPromptVersion;
}

/** An operation's model config: its history, live config and draft. */
export const getRegistryModel = (op: string) =>
  request<S.RegistryModelDetail>(`${V1}/admin/llm-registry/models/${enc(op)}`);

/** Create the operation's model draft, or replace the one the screen holds.
 *  Prices left out are filled by the server from the known list prices
 *  (and `prices_as_of` says as of when); an unknown model must be priced. */
export async function saveRegistryModelDraft(op: string, body: S.RegistryModelDraftIn): Promise<S.RegistryModelDraftSaved> {
  const response = await authorizedFetch(`${V1}/admin/llm-registry/models/${enc(op)}/draft`, json("PUT", body));
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as S.RegistryModelDraftSaved;
}

/** One tiny call to `deployment` on the operation's draft (else live)
 *  config: the model build Azure serves, or why the call failed. It spends
 *  money and is allowed in prod. */
export async function testRegistryModelCall(op: string, deployment: string): Promise<S.RegistryTestCall> {
  const response = await authorizedFetch(`${V1}/admin/llm-registry/models/${enc(op)}/test-call`, json("POST", { deployment }));
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as S.RegistryTestCall;
}

/** Discard a draft (kept as `discarded`; its number is never reused). The
 *  action routes name the kind in the singular: `/prompt/{name}/draft`. */
export async function discardRegistryDraft(kind: "prompt" | "model", name: string): Promise<void> {
  const response = await authorizedFetch(`${V1}/admin/llm-registry/${kind}/${enc(name)}/draft`, { method: "DELETE" });
  if (!response.ok) throw await refusal(response);
}

type RegistryKind = "prompt" | "model";
const draftPath = (kind: RegistryKind, name: string) => `${V1}/admin/llm-registry/${kind}/${enc(name)}`;

/** What an eval of the draft would cost (INR), what is left of the
 *  caller's daily spend cap (null: no cap), and the plan's item count.
 *  Nothing is started. */
export async function getRegistryEvalEstimate(kind: RegistryKind, name: string, includeJudge: boolean): Promise<S.RegistryEvalEstimate> {
  const response = await authorizedFetch(`${draftPath(kind, name)}/draft/eval/estimate${qs({ include_judge: includeJudge })}`);
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as S.RegistryEvalEstimate;
}

/** Queue the draft's eval (202). A 409 says why not: over the cap, another
 *  eval running, prod, or a review-only operation. */
export async function startRegistryEval(
  kind: RegistryKind, name: string, includeJudge: boolean, key: string,
): Promise<S.RegistryEvalAccepted> {
  const response = await authorizedFetch(
    `${draftPath(kind, name)}/draft/eval`, keyed(key, json("POST", { include_judge: includeJudge })),
  );
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as S.RegistryEvalAccepted;
}

/** One eval run: status, progress, verdict, scores (with trace ids), spend. */
export const getRegistryEval = (id: string) =>
  request<S.RegistryEvalRun>(`${V1}/admin/llm-registry/evals/${enc(id)}`);

/** Make the draft live. A 409 carries the gate's reason in `detail`. */
export async function approveRegistryDraft(kind: RegistryKind, name: string, note: string | null): Promise<S.RegistryChange> {
  const response = await authorizedFetch(`${draftPath(kind, name)}/draft/approve`, json("POST", { note }));
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as S.RegistryChange;
}

/** Make a retired version live again (no eval: it was live before). Allowed in prod. */
export async function rollbackRegistryVersion(kind: RegistryKind, name: string, version: number): Promise<S.RegistryChange> {
  const response = await authorizedFetch(`${draftPath(kind, name)}/rollback`, json("POST", { version }));
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as S.RegistryChange;
}

// ----------------------------------------------------------- Batches (admin)

const batchPath = (batchId: string) => `${V1}/batches/${enc(batchId)}`;

/** Newest first. */
export const listBatches = (limit: number, offset: number) =>
  request<{ batches: S.Batch[]; total: number }>(`${V1}/batches${qs({ limit, offset })}`);

export const createBatch = (body: In["BatchIn"], key: string) =>
  request<S.BatchDetail>(`${V1}/batches`, keyed(key, json("POST", body)));

/** With `limit` of its Reports from `offset` on. The answer to every change of
 *  a Batch has the first of them. */
export const getBatch = (batchId: string, limit: number, offset: number) =>
  request<S.BatchDetail>(`${batchPath(batchId)}${qs({ limit, offset })}`);

/** Raising the limit resumes nothing. */
export const changeBatch = (batchId: string, changes: In["BatchPatchIn"]) =>
  request<S.BatchDetail>(batchPath(batchId), json("PATCH", changes));

/** Reports FDI holds already. 409, also with `refused`, when none was added. */
export const addBatchReports = (batchId: string, docIds: string[]) =>
  request<In["BatchReportsOut"]>(
    `${batchPath(batchId)}/reports`, json("POST", { doc_ids: docIds } satisfies In["BatchReportsIn"]));

export const removeBatchReport = (batchId: string, docId: string) =>
  remove(`${batchPath(batchId)}/reports/${enc(docId)}`);

/** As `retryProcessing`, but paid for by the Batch. */
export const retryBatchReport = (batchId: string, docId: string, agreed: S.RetryRequest, key: string) =>
  request<S.Processing>(`${batchPath(batchId)}/reports/${enc(docId)}/retry`, keyed(key, json("POST", agreed)));

export const startBatch = (batchId: string, key: string) =>
  request<S.BatchDetail>(`${batchPath(batchId)}/start`, keyed(key, { method: "POST" }));

export const pauseBatch = (batchId: string) =>
  request<S.BatchDetail>(`${batchPath(batchId)}/pause`, { method: "POST" });

/** May answer with the Batch still paused, at its spending limit. */
export const resumeBatch = (batchId: string) =>
  request<S.BatchDetail>(`${batchPath(batchId)}/resume`, { method: "POST" });

// ------------------------------------------------- Report processing (admin)

/** Steps that stopped, the last one first (#226). */
export const listStoppedSteps = (kind: string | null, cursor: string | null) =>
  request<S.StoppedSteps>(`${V1}/processing/stopped${qs({ kind, cursor })}`);

/** What a Retry is for: some steps, or all that stopped in one way. */
export type RetryChoice = { stepIds: string[] } | { kind: string };

export const getStoppedRetryCost = (choice: RetryChoice) =>
  request<S.StoppedRetryCost>(`${V1}/processing/stopped/retry-cost${
    qs("kind" in choice ? { kind: choice.kind } : { step_id: choice.stepIds })}`);

/** Retry the Reports that were counted in the cost, and for no more than that.
 *  Without a key: each Report is started by itself, and one sent again joins
 *  what is open. */
export const retryStopped = (shown: S.StoppedRetryCost) =>
  request<S.StoppedRetry>(`${V1}/processing/stopped/retry`, json("POST", {
    step_ids: shown.step_ids,
    accepted_cost_inr: shown.cost_inr,
    accepted_unknown_cost: shown.unknown_cost,
  } satisfies In["RetryStoppedIn"]));

export const listServiceStates = () =>
  request<{ services: S.ServiceState[] }>(`${V1}/processing/services`);
