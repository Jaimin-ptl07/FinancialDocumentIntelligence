# Financial Document Intelligence (FDI)

A platform that turns public annual-report PDFs into structured, provenance-linked financial facts — OCR, semantic chunking, retrieval, extraction, and a financial object graph — with a "Statutory Ledger" UI.

## Deployment

**Gated demo**:
The deployed FDI v2 environment — a public HTTPS URL behind a login wall, used only by invited people. The gate protects operating cost (Azure DI/OpenAI spend), not user data. Designed to open up: the same deployment becomes a Public demo without re-architecting the gate.
_Avoid_: "production deployment" (unqualified), "SaaS", "public beta"

**Public demo**:
The Gated demo with the login wall removed — anyone may visit and upload. Rate limits and cost caps, not the gate, become the primary safeguard.
_Avoid_: "open beta", "launch"

## Access

**Invitee**:
A person whose account an admin creates directly. The only way identity enters the Gated demo — there is no self-signup.
_Avoid_: "customer", "subscriber", "registered user"

**Production**:
An FDI environment that runs unattended: deployed off a developer machine, reachable by its intended audience, and observable when it fails. The Gated demo is FDI's first Production environment.
_Avoid_: using "production" to mean merely "runs in Docker"

**Public filing**:
The only class of document the Gated demo accepts — annual reports and filings published on public exchanges.
_Avoid_: "client document", "private financials" (out of scope by decision, 2026-10-07)

## Companies

**Company**:
The issuer behind a set of Public filings, identified by its corporate registration number (CIN) and known by many names (aliases, tickers). One Company publishes many reports across years. Shared by every Invitee — Public filings carry no per-user ownership.
_Avoid_: "entity" (overloaded with cross-document entity clustering), "tenant", "client"

**Report**:
One Company's annual report for one Fiscal year. Uploading a corrected or re-downloaded copy adds a new version of the same Report, not a new Report. A Report usually holds both standalone and consolidated statements, so basis belongs to its statements, not to the Report.
_Avoid_: "document" when the Report is meant (a document is one uploaded PDF), "filing" for a single version

**Fiscal year**:
The reporting period a Report covers, written `FY2025-26` for the year ending 31 March 2026 (the Indian April–March year). Distinct from when the Report was published.
_Avoid_: "FY26", "2025" (ambiguous between the year a period starts, ends or is published)

**Awaiting confirmation**:
A Report whose issuer FDI could not identify confidently — no CIN printed, several CINs with no clear winner, or only a company name — and which therefore sits under no Company until an Invitee confirms one. Also a Report an Invitee uploaded into a Company that prints another issuer's CIN: it stays shown under the Company it was uploaded into, but is neither researched nor projected as that Company's until an Invitee confirms or corrects it (ADR-0020). Also a second Report for a Company and Fiscal year that already have one: the first stays in use until an Invitee confirms that the second replaces it, or corrects the second's Company or Fiscal year (#183). A Report printing neither a CIN nor a company name is _unidentified_. An Invitee's confirmation or correction of a Report's Company or Fiscal year is recorded with who and when, and re-processing the Report never undoes it.
_Avoid_: "unlinked" (says nothing about why), "pending" (overloaded with processing)

**Processing run**:
One request to process a Report, from its starting step until nothing is left to run. It ends *complete*, *finished with gaps*, *stopped* or *cancelled*, and keeps its times, attempts, failures and cost. A Report has at most one open at a time.
_Avoid_: "job" (the queueing mechanism), "ingestion", "run" unqualified (an Agent run and an Extraction run are different things)

**Finished with gaps**:
A Processing run with nothing left to run whose Report can be searched or has figures, but where something is missing and named. Never shown as finished. It says nothing about whether the figures are right.
_Avoid_: "partial success", "completed_partial" (an Agent run's outcome)

**Batch**:
A named set of Processing runs an admin starts, pauses and resumes together, under one spending limit. A Report that stops never stops its Batch.
_Avoid_: "bulk job", "import"

## Extraction

**Extraction schema**:
A named list of Fields an Invitee wants read out of Reports. Published versions never change; editing produces the next version, published with a change note. FDI ships one standard Extraction schema, a read-only **system schema**; an Invitee's own schemas start empty or as a **fork** of a published version, which records where it came from (ADR-0022).
_Avoid_: "template", "form", "the schema" (ambiguous with database schemas)

**Field**:
One thing to read from a Report — its name, meaning, data type, unit and instructions. A Field's identity survives across versions; its definition may change between them.
_Avoid_: "column", "attribute", "tag" (a tag is the standard schema's code for a Field, e.g. `PATR`)

**Extraction run**:
One request to read a set of Fields from a set of Reports with one Extraction schema version. Only Fields whose result is missing or out of date cost anything. A **draft run** reads with the schema's draft instead, frozen when it starts: a dry run whose values are shown on the run but never stand as FDI's values, and are never reviewed, until a run of a published version reuses them (ADR-0023).
_Avoid_: "job" (a job is how any long request is queued, not what it does), "test run" for a draft run

**Extracted value**:
What an Extraction run read for one Field in one Report, with its source location. An Invitee may accept, correct or reject it; the value as read is kept beside the review. Where the model returned only the beginning of the one printed figure that fits (99 for `99,883`), the value as read is the whole figure, and the model's number is kept with it. It needs review when its confidence is low, it breaks one of the Field's rules, or its own quoted text or the Report's other tax lines contradict it.
_Avoid_: "fact" (a financial fact is the canonical, cross-Report observation — S5)

## Financial knowledge

**Concept**:
A line of financial meaning from FDI's standard taxonomy — "Profit after tax", "Trade receivables" — identified by its tag (e.g. `PATR`). Different Reports print it under different labels; the Concept is what they share.
_Avoid_: "field" (a Field is what an Extraction schema asks for; it may name a Concept), "line item" (a printed row)

**Observation**:
One value one source states for one Concept, Fiscal year and basis: a Report's statement face or note (printed, with its unit — "₹ crore"), a subtotal FDI composed from printed components, or an Invitee-accepted or corrected Extracted value. A Report observes its own Fiscal year (the current column) and usually the previous one (the comparative column), so one Fiscal year can have several Observations. A printed nil ("-") is an Observation with no value: the issuer said nothing is there.
_Avoid_: "fact" for a single Report's number

**Financial fact**:
The value FDI stands behind for one Company, Concept, Fiscal year and basis, chosen from its Observations by a fixed rule, with every Observation kept beside it.
_Avoid_: "extracted value" (that is one Extraction run's read of one Field)

**Restatement**:
A later Report printing a different value, on the same statement-face line, for an earlier Fiscal year than that year's own Report did — beyond the rounding of either's printed precision. Both Observations are kept; the Financial fact follows the latest Report, and says it was restated.
_Avoid_: "correction", "error" (a restatement is the issuer's own revision, not a mistake by FDI)

**Sources differ**:
Two Reports' Observations of one Financial fact disagreeing anywhere other than on the same face line — typically a note row, or two different lines read as one Concept. Recorded beside the fact, never called a Restatement: it may be FDI's reading, not the issuer's revision.
_Avoid_: "restatement" for this

**Metric**:
A named calculation over Financial facts — operating margin, revenue growth, debt to equity — with a fixed formula. Computed by FDI, never by the model. One that cannot be computed says why (`not_computable`: an input is missing; `not_comparable`: inputs cannot be combined).
_Avoid_: "ratio" when the calculation is not a ratio (growth), "KPI"

**Comparable**:
Two Financial facts or Metric results that may be set side by side: same basis, same unit once normalised, period ends on the same day of the year, and no restated input. Decided by rule, never by judgement.

## Agents

**Agent run**:
One execution of the agent system answering one request from an Invitee — planned, delegated, checked and answered, or failed, cancelled or awaiting approval. It survives a worker crash and continues where it stopped.
_Avoid_: "job" (the queueing mechanism), "session", "conversation" (one conversation holds many Agent runs)

**Agent task**:
One piece of an Agent run handed to one specialist agent, with its own status and result.
_Avoid_: "step", "subtask"

**Execution budget**:
The limits an Agent run is held to by the runtime, never by the model — model steps, specialist dispatches, tool calls per Agent task, tokens and wall-clock time. Fixed when the run is submitted. A run that reaches one stops with what it has found (`completed_partial`) and says which limit stopped it. That includes the per-task tool-call limit. An Agent task forced to finish by its tool calls or turns is *truncated*, and its run ends `completed_partial` with `max_tool_calls`, even when the rest of the run went to plan. A run the Invitee's rejection or a hard limit stopped keeps that reason.
_Avoid_: "max rounds" (that is `/ask`'s name for its step limit), "quota" (a quota is the per-Invitee rate limit)

**Daily spend cap**:
The most an Invitee's Agent runs and Extraction runs may spend on the model in one UTC day, in INR. Each call is priced at the Model config it used. An admin's eval runs and model test calls count toward the admin's own cap. Checked when work is submitted (refused with a 429 once it is spent) and enforced inside a run, which stops with what it has found when its share runs out. An Invitee can see what they have spent and what is left.
_Avoid_: "quota" (a quota counts requests, not money), "budget" (an Execution budget is one run's)

**Failure matrix**:
The agent system's failure cases (design §13.4) -- a model, store or worker failing in each way it can -- each run as a fault-injection scenario with the outcome an Invitee and an operator must observe and the recovery time. A release check, not a CI gate.

**Run event**:
A progress record an Agent run emits for the Invitee to follow — a specialist started, a tool was called, Evidence was found, the run finished. Never the model's private reasoning.
_Avoid_: "log", "trace", "thought"

**Conversation**:
An Invitee's ongoing thread of questions and answers, about one or more Companies it is scoped to (or every Report FDI holds). Each question starts an Agent run, which stays inside that scope; later questions can build on what earlier runs verified. Its answer streams in only after the answer policy has passed it (ADR-0019).
_Avoid_: "chat session", "thread" (a thread is the runtime's checkpoint identity)

**Claim**:
One checkable statement inside an answer — a figure ("TCS's FY2025-26 consolidated PAT was ₹49,454 crore") or a qualitative statement ("margins fell because of higher employee costs") — tied to the Evidence it rests on. Every Claim is verified, unsupported, contradicted or inconclusive.
_Avoid_: "fact" (a Financial fact is FDI's stored value; a Claim is something an answer asserts), "finding" for a single statement

**Specialist**:
A role inside an Agent run -- Research, Verification (S7); Extraction, Analytics, Comparison, Reporting (S8) -- with its own prompt, the tools it may call and its own budget. Not a service.
_Avoid_: "sub-agent", "worker" (a worker is a Celery process)

**Verified**:
A Claim whose checks passed: for a figure, every deterministic check against its Evidence, the Financial facts and the recomputed Metric; for a qualitative Claim, its Evidence exists and the verifier judged it supported. Report text addressed to an AI supports no Claim, and a headline figure that contradicts the Financial fact is not verified. Only verified Claims reach an answer; the others are listed apart as not verified, with why.
_Avoid_: "confirmed", "validated" (validation is the graph's reconciliation checks on a Report)

**Approval**:
An Agent run's request for an Invitee's yes or no before an action that changes or deletes data, saying what the action is, why it is asked and what it would cost or change. The run waits until it is answered; the answer may carry the Invitee's note. A rejection ends the run's work, and it answers from what it had verified.
_Avoid_: "confirmation dialog", "review" (review is for Extracted values)

**Activity block**:
What an Agent run did for one question, drawn inline above its reply from the run's Run events: the plan as a checklist, each Specialist's task with its tool calls, and any Approval where it was asked (ADR-0021). Collapsed to one line once the run ends.
_Avoid_: "timeline" (S9's side panel, retired from the chat), "trace" (an OpenTelemetry trace is the operator's)

## Research

**Research session**:
A saved, named investigation of one Company — its question, the Agent runs that worked on it, and the Findings they verified — that an Invitee can reopen and extend later.
_Avoid_: "conversation" (a Conversation is the message thread; a Research session is what is kept from it), "project"

**Finding**:
A conclusion within a Research session — "operating margin fell 2.1 points in FY2025-26, mostly from employee costs" — built from Claims and their Evidence, with its own verification status.
_Avoid_: "claim" (a Claim is one checkable statement; a Finding groups them into a conclusion), "insight"

**Research report**:
A document FDI writes from a Research session's verified Findings — analysis, multi-year comparison, risk summary — with every figure cited. Never confused with a Report (an issuer's annual report).
_Avoid_: "report" on its own, "export"

**Evidence snapshot**:
What one cited piece of Evidence said, and where, when a Finding was saved -- its text, location and the Report version it was read from -- so the Finding stays checkable after the Report is re-ingested.
_Avoid_: "cache", "copy" (Evidence ids still name the location; the snapshot keeps what was read there)

**Evidence**:
A located piece of one Report version — a passage, a table, a table cell, a page, or a financial fact — that an answer can point at. Its identity comes from where it is in the Report, never from how it was found or how well it ranked, so the same passage found two ways is the same Evidence.
_Avoid_: "chunk" (a chunk is how text is indexed, one possible kind of Evidence), "source", "context"

**Evidence package**:
What one retrieval request returns: the Evidence found, each Report in scope marked matched, no match or not processed, and which retrieval paths answered, degraded or were skipped. Not processed (the Report has not reached the stage a path reads) is never the same as no match (it has, and nothing matched).
_Avoid_: "search results", "hits"

**Audit event**:
One append-only record of who did what, when -- an Invitee creating a Company, confirming a Report's Company, posting a question, publishing a schema version, reviewing an Extracted value -- written in the same transaction as the change it records. An Invitee sees their own; an admin sees everyone's. Agent runs are linked from it, never copied into it (ADR-0018).
_Avoid_: "log" (a log line is diagnostics, not a record), "history" (each change table keeps its own), "Run event" (that is an Agent run's progress)

**Workspace**:
An Invitee's working set of Companies — a view for focusing research, never an access boundary. Two Workspaces holding the same Company see the same reports and facts.
_Avoid_: "tenant", "organization", "account"

## Prompts and models

**Prompt version**:
One numbered text of one of FDI's prompts (`research`, `synthesize`, `semantic_classify`, …), identified by its name, version and hash. It is a Draft, Live, retired or discarded; once approved, its text never changes. Every model call records the Prompt version it used (ADR-0025).
_Avoid_: "template", "prompt" alone when a specific version is meant

**Model config**:
One numbered choice of the model for one kind of call (an operation such as `research.turn` or `extract.field`): the Azure deployment, the model family, the temperature and the prices per million tokens. Every call is priced at its Model config's prices, in the ledger and against the Daily spend cap. It is versioned and gated separately from Prompt versions.
_Avoid_: "deployment" (the Azure name it points at), "model settings" (`FDI_GPT_*` only seed new operations and serve an outage)

**Draft** (of a Prompt version or Model config):
The one editable candidate for a prompt name or operation, made by the admin on the Prompts & models screen or from code. It is never served to an Invitee's work. Only an eval runs it, and the model test call sends one request to a draft config's deployment. It becomes Live only when the admin approves it through the Eval gate, or it is discarded.
_Avoid_: "Approval" for approving a Draft (an Approval is an Agent run's question to an Invitee); confusing it with an Extraction schema's draft, which an Invitee owns and publishes

**Live**:
The Prompt version or Model config that new work uses now. There is exactly one per prompt name and per operation. A run uses the versions that were Live when it started, for its whole life, so an approval affects only work that starts after it. One exception: a redelivered Extraction run pins again, to what is Live then.
_Avoid_: "production" (an environment, not a version), "current", "active"

**Eval gate**:
The rule a Draft must pass before the admin may approve it: the eval that covers its operation, run on the same items for Live and for the Draft, must show no drop in any per-kind score and no item Live got right that the Draft gets wrong. There is no tolerance and no override. The evidence goes stale once Live or the Draft changes. The optional LLM judge never gates.
_Avoid_: "test", "benchmark" (the benchmark is what the S1 eval runs)

**Review-only operation**:
An operation no eval covers yet (`semantic.classify`, `extract.field`, `eval.judge`, `report.write`, `ask.turn`), whose Drafts the admin approves on review alone. Here, "review" means the admin's reading of a Draft. It is not the review of Extracted values.
_Avoid_: "ungated" (the admin's review is the gate)

**Code draft**:
A Draft made by the deploy step when a prompt's text in code differs from every Prompt version of its name. Live is unchanged until the admin approves it. Only `local` makes them; prod logs the drift instead.
_Avoid_: "migration", "auto-update"

**Promotion**:
Copying the versions approved on `local`, with their eval evidence, to `prod` (`fdi-agent registry-export` / `registry-import`). Each keeps its name, number and hash. Prod does not re-run the eval, and does no drafting or evals of its own; it may roll back.
_Avoid_: "deploy" (a deploy ships code), "sync"
