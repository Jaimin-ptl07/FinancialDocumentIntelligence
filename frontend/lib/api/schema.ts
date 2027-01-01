/** Names for the generated `/api/v1` shapes (lib/api/v1.d.ts, generated from
 *  the backend's OpenAPI document -- never edit that file by hand).
 *
 *  A few v1 bodies carry JSON objects the backend types as `dict` (a Claim,
 *  a citation, a bounding region): those are stored documents with a shape
 *  defined in the backend's domain (`fdi.modules.agents.domain.claims.claim_body`,
 *  `fdi.modules.research.supervisor.verification.citation_of`), not request models. Their
 *  shapes are written out below, beside the function that produces them, and
 *  every reader treats a missing key as absent rather than trusting it. */

import type { components } from "./v1";

type Schemas = components["schemas"];

export type Company = Schemas["CompanyOut"];
export type CompanySummary = Schemas["CompanySummaryOut"];
export type CompanyUpload = Schemas["CompanyUploadOut"];
export type CompanyReport = Schemas["fdi__api__v1__companies__ReportOut"];
/** The Report already filed for a Company and Fiscal year (#183). */
export type ExistingReport = Schemas["ExistingReportOut"];
/** What happened to a Report, in the API's words (E2, #224). */
export type Processing = Schemas["ProcessingOut"];
export type RetryRequest = Partial<Schemas["RetryIn"]>;
export type Identifier = Schemas["IdentifierOut"];
export type WorkspaceSummary = Schemas["WorkspaceSummaryOut"];
export type Workspace = Schemas["WorkspaceOut"];
export type ChangeEntry = Schemas["ChangeOut"];

export type ExtractionSchemaSummary = Schemas["SchemaOut"];
export type SchemaVersion = Schemas["VersionOut"];
export type SchemaVersionSummary = Schemas["VersionSummaryOut"];
export type SchemaDraft = Schemas["DraftOut"];
export type SchemaField = Schemas["FieldOut"];
export type FieldInput = Schemas["FieldIn"];
export type FieldPatch = Schemas["FieldPatch"];
export type VersionDiff = Schemas["VersionDiffOut"];
export type SchemaGroup = Schemas["GroupOut"];
export type DraftStatus = Schemas["DraftStatusOut"];
export type SchemaLineage = Schemas["LineageOut"];
export type SchemaValidation = Schemas["ValidationOut"];
export type ValidationIssue = Schemas["IssueOut"];
export type ExtractionPlan = Schemas["PlanOut"];
export type ExtractionRun = Schemas["RunOut"];
export type ExtractionRunAccepted = Schemas["RunAccepted"];
export type ResultTable = Schemas["ResultTableOut"];
export type ResultRow = Schemas["ReportRowOut"];
export type ResultColumn = Schemas["ColumnOut"];
export type ExtractedValue = Schemas["ValueOut"];
export type Review = Schemas["ReviewOut"];
export type RunComparison = Schemas["CompareOut"];
export type ComparedField = Schemas["CompareFieldOut"];
export type ComparedCell = Schemas["CompareCellOut"];

// The prompt & model registry (admin only, spec 2026-12-02 sec 5.6).
export type RegistryContext = Schemas["ContextOut"];

// Report processing, for admins (#226)
export type Batch = Schemas["BatchOut"];
/** A Batch with one page of its Reports. */
export type BatchDetail = Schemas["BatchDetailOut"];
export type BatchReport = Schemas["BatchReportOut"];
export type RefusedReport = Schemas["RefusedReportOut"];
export type StoppedStep = Schemas["StoppedStepOut"];
export type StoppedKind = Schemas["StoppedKindOut"];
export type StoppedSteps = Schemas["StoppedStepsOut"];
export type StoppedRetryCost = Schemas["RetryCostOut"];
export type StoppedRetry = Schemas["RetryStoppedOut"];
export type RetryOutcome = Schemas["RetriedReportOut"]["outcome"];
export type ServiceState = Schemas["ServiceStateOut"];
export type RegistryOperation = Schemas["OperationOut"];
export type RegistryDraftSummary = Schemas["DraftSummaryOut"];
export type RegistryGate = Schemas["GateOut"];
export type RegistryLivePrompt = Schemas["LivePromptOut"];
export type RegistryLiveModel = Schemas["LiveModelOut"];
export type RegistryPromptDetail = Schemas["PromptDetailOut"];
export type RegistryPromptVersion = Schemas["PromptVersionOut"];
export type RegistryPromptDraftIn = Schemas["PromptDraftIn"];
export type RegistryModelDetail = Schemas["ModelDetailOut"];
export type RegistryModelConfig = Schemas["ModelConfigOut"];
export type RegistryModelDraftIn = Schemas["ModelDraftIn"];
export type RegistryModelDraftSaved = Schemas["ModelDraftSavedOut"];
export type RegistryTestCall = Schemas["TestCallOut"];
export type RegistryEvalEstimate = Schemas["EvalEstimateOut"];
export type RegistryEvalAccepted = Schemas["EvalAcceptedOut"];
export type RegistryEvalRun = Schemas["EvalRunOut"];
export type RegistryChange = Schemas["RegistryChangeOut"];

export type Evidence = Schemas["EvidenceOut"];
export type InspectedEvidence = Schemas["InspectedEvidenceOut"];

export type Fact = Schemas["FactOut"];
export type Observation = Schemas["ObservationOut"];
export type History = Schemas["HistoryOut"];
export type HistoryRow = Schemas["HistoryRowOut"];
export type HistoryCell = Schemas["HistoryCellOut"];
export type MetricDefinition = Schemas["MetricOut"];
export type MetricResult = Schemas["MetricResultOut"];
export type Calculation = Schemas["CalculationOut"];
export type Comparison = Schemas["ComparisonOut"];
export type Basis = "consolidated" | "standalone";

export type AgentRun = Schemas["AgentRunOut"];
export type AgentRunSummary = Schemas["AgentRunSummaryOut"];
export type AgentTask = Schemas["AgentTaskOut"];
export type Approval = Schemas["ApprovalOut"];
export type RunEvent = Schemas["RunEventOut"];
export type RunEventPage = Schemas["RunEventPageOut"];
/** The Run event payloads the chat's activity block reads (UX4, #85; the
 *  backend's `fdi.modules.agents.routers.events`). */
export type PlanCreatedPayload = Schemas["PlanCreatedPayload"];
export type TaskStartedPayload = Schemas["TaskStartedPayload"];
export type TaskCompletedPayload = Schemas["TaskCompletedPayload"];
export type ToolStartedPayload = Schemas["ToolStartedPayload"];
export type ToolCompletedPayload = Schemas["ToolCompletedPayload"];
export type ApprovalRequestedPayload = Schemas["ApprovalRequestedPayload"];
export type ApprovalDecidedPayload = Schemas["ApprovalDecidedPayload"];

export type Conversation = Schemas["ConversationOut"];
export type ConversationList = Schemas["ConversationListOut"];
export type ConversationEvent = Schemas["ConversationEventOut"];
export type ConversationEventPage = Schemas["ConversationEventPageOut"];
export type Message = Schemas["MessageOut"];
export type Posted = Schemas["PostedOut"];

export type ResearchSession = Schemas["SessionOut"];
export type Finding = Schemas["FindingOut"];
export type EvidenceSnapshot = Schemas["SnapshotOut"];
export type SessionResults = Schemas["ResultsOut"];
export type AnalyticsResult = Schemas["AnalyticsResultOut"];
export type ComparisonResult = Schemas["ComparisonResultOut"];
export type ResearchReport = Schemas["fdi__api__v1__research__ReportOut"];
export type ResearchReportAccepted = Schemas["ReportAccepted"];
export type ResearchReportExport = Schemas["ExportOut"];

// ----------------------------------------------------------------- documents

export type ClaimStatus = "pending" | "verified" | "unsupported" | "contradicted" | "inconclusive";

/** One verification check of a Claim (`fdi.modules.agents.domain.claims.CheckResult`).
 *  `passed: null` means the check did not apply. */
export interface ClaimCheck {
  check: string;
  passed: boolean | null;
  detail: string;
}

/** A Claim as `fdi.modules.agents.domain.claims.claim_body` writes it. */
export interface Claim {
  claim_id: string;
  text: string;
  kind: "figure" | "qualitative";
  evidence_ids: string[];
  company_id: string | null;
  concept: string | null;
  metric: string | null;
  fiscal_year: string | null;
  basis: string | null;
  value: string | null;
  unit: string | null;
  status: ClaimStatus;
  checks: ClaimCheck[];
  reason: string | null;
  task_id: string | null;
}

/** An answer's "not verified" entry (`fdi.modules.agents.domain.answer_policy.not_verified_section`). */
export interface NotVerified {
  claim_id: string;
  text: string;
  status: Exclude<ClaimStatus, "verified" | "pending">;
  reason: string;
}

/** A bounding region on a PDF page, in inches from the top-left corner.
 *  Azure Document Intelligence writes `pageNumber`; FDI's own projections
 *  write `page_number` -- both are read. */
export interface Region {
  page_number?: number | null;
  pageNumber?: number | null;
  polygon: number[];
}

/** A cited Evidence of an answer (`fdi.modules.research.supervisor.verification.citation_of`).
 *  `claims` are the 1-based numbers of the verified Claims it supports --
 *  the `[n]` marks in the answer text. */
export interface Citation {
  evidence_id: string;
  kind: string;
  claims: number[];
  doc_id: string;
  doc_key: string | null;
  version: number | null;
  company_id: string | null;
  fiscal_year: string | null;
  page: number | null;
  section: string | null;
  basis: string | null;
  table_index: number | null;
  row_label: string | null;
  column_header: string | null;
  chunk_id: string | null;
  bounding_regions: Region[];
}

/** Where a Research report's cited Evidence was found
 *  (`fdi.modules.research.domain.report.Citation`, from its Evidence snapshot). */
export interface ReportCitation {
  evidence_id: string;
  doc_id: string | null;
  doc_key: string | null;
  fiscal_year: string | null;
  page: number | null;
  section: string | null;
  row_label: string | null;
  column_header: string | null;
}

/** A Research report's body (`fdi.modules.research.domain.report.body_to_dict`): every
 *  paragraph and table cites verified Claims by their number `n`. */
export interface ReportBody {
  title: string;
  kind: string;
  sections: {
    heading: string;
    paragraphs: { text: string; claims: number[] }[];
    tables: { title: string; columns: string[]; rows: string[][]; claims: number[] }[];
  }[];
  claims: { n: number; finding: string; claim: Claim; citations: ReportCitation[] }[];
  not_verified: NotVerified[];
}

export function reportBody(report: Pick<ResearchReport, "body">): ReportBody | null {
  const body = report.body as Partial<ReportBody> | null;
  if (!body || !Array.isArray(body.sections)) return null;
  return {
    title: typeof body.title === "string" ? body.title : "",
    kind: typeof body.kind === "string" ? body.kind : "",
    sections: body.sections,
    claims: Array.isArray(body.claims) ? body.claims : [],
    not_verified: Array.isArray(body.not_verified) ? body.not_verified : [],
  };
}

const asArray = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : []);

/** A message's Claims, citations and not-verified list, typed. */
export function messageParts(message: Pick<Message, "claims" | "citations" | "not_verified">) {
  return {
    claims: asArray<Claim>(message.claims),
    citations: asArray<Citation>(message.citations),
    notVerified: asArray<NotVerified>(message.not_verified),
  };
}

/** The same parts out of a run's `result` (an `/ask` body or a supervisor
 *  outcome), which is untyped JSON on AgentRunOut. */
export function resultParts(result: unknown) {
  const body = (result ?? {}) as Record<string, unknown>;
  return {
    answer: typeof body.answer === "string" ? body.answer : null,
    kind: typeof body.kind === "string" ? body.kind : null,
    claims: asArray<Claim>(body.claims),
    citations: asArray<Citation>(body.citations),
    notVerified: asArray<NotVerified>(body.not_verified),
  };
}

// ----------------------------------------------------------------- audit log

export type AuditEvent = Schemas["AuditEventOut"];
export type AuditEventList = Schemas["AuditEventListOut"];
export type AuditEventDetail = Schemas["AuditEventDetailOut"];
export type AuditSubject = Schemas["AuditSubjectOut"];

/** An Approval as the Audit log's run summary carries it
 *  (`fdi.modules.audit.repositories.log.agent_run_summary`): who answered it, when, and
 *  the note they wrote with the decision (#85; absent before it). */
export interface AuditApproval {
  approval_id: string;
  action: string;
  arguments_summary: string;
  status: string;
  decided_by_email: string | null;
  decided_at: string | null;
  note?: string | null;
}

/** The linked Agent run's summary on `GET /audit-events/{id}`
 *  (`fdi.modules.audit.repositories.log.agent_run_summary`), untyped JSON on the wire. A
 *  run that is gone has only `id` and `exists: false`. */
export interface AuditRunSummary {
  id: string;
  exists: boolean;
  status: string | null;
  stop_reason: string | null;
  request: string | null;
  conversation_id: string | null;
  research_session_id: string | null;
  company_id: string | null;
  steps: number | null;
  tool_calls: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  created_at: string | null;
  finished_at: string | null;
  approvals: AuditApproval[];
  events_path: string | null;
}

export function auditRunSummary(raw: unknown): AuditRunSummary | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.id !== "string") return null;
  const s = (k: string) => (typeof r[k] === "string" ? (r[k] as string) : null);
  const n = (k: string) => (typeof r[k] === "number" ? (r[k] as number) : null);
  return {
    id: r.id,
    exists: r.exists !== false,
    status: s("status"),
    stop_reason: s("stop_reason"),
    request: s("request"),
    conversation_id: s("conversation_id"),
    research_session_id: s("research_session_id"),
    company_id: s("company_id"),
    steps: n("steps"),
    tool_calls: n("tool_calls"),
    input_tokens: n("input_tokens"),
    output_tokens: n("output_tokens"),
    created_at: s("created_at"),
    finished_at: s("finished_at"),
    approvals: asArray<AuditApproval>(r.approvals),
    events_path: s("events_path"),
  };
}
