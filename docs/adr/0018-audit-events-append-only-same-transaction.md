---
status: accepted
---

# Audit events: one append-only table, written in the changing transaction

Who did what, and when, was spread across `company_change`, `report_link_change`, `value_review`, `agent_event`, `agent_approval`, `extraction_run` and others, with no single query behind an Audit log (#88, epic #90).

## Decision

- **One table, `audit_event`** (migration 0027). Columns:
  - `occurred_at` (`clock_timestamp()`, so two events in one transaction keep their order)
  - `user_id`, and `actor_kind` (`user` / `agent` / `system`)
  - `action`, a dotted verb: `company.created`, `report.link_confirmed`, `schema.published`, `extracted_value.reviewed`
  - `path`: `research` / `extraction` / `filings` / `schema`
  - `subject_type` and `subject_id`, plus `company_id` and `workspace_id` for filtering
  - `summary`, one readable sentence
  - `details`, JSONB bounded to 8 KiB by `fdi.core.audit.bound_details`, with a 16 KiB CHECK as a backstop
  - `request_id`, the request's correlation id

  Subjects are named, not foreign keys, so a deleted Workspace or Report keeps its history. Only `user_id` references `app_user`, and accounts are deactivated, never deleted.
- **Written in the same transaction as the change.** `fdi.platform.db.audit_repository.record_audit(session, ...)` is the only writer. It adds the row to the caller's session and never commits, flushes or opens a transaction of its own. A change that commits always has its row, and a request that fails after recording leaves none. Each route records after its service call and before its commit. Routes that queue work record inside the job-submission transaction (`submit_job`'s `enqueue` / `before_commit`). A Report upload records inside `intake_document`'s transaction (`on_created`).
- **One event per mutating request.** Each mutating `/api/v1` route declares its action(s) with `@audited(...)` (`fdi.api.audit`). `tests/unit/test_audit_coverage.py` enumerates the router's POST/PUT/PATCH/DELETE routes and fails on any that is neither declared nor on its allowlist with a reason. The allowlist holds pure computations and reads: `/extractions/plan`, `/retrieval`, `/analytics/*`. An autouse sentinel in `tests/integration/conftest.py` then checks, for every integration test, that a 2xx answer from a declared route wrote exactly one row with a declared action under its request id, and that a refused one wrote none. Schema draft edits (replace, add, change or remove a Field) are one action, `schema.draft_edited`.
- **Append-only by trigger, not by grant.** Compose creates one Postgres role (`POSTGRES_USER`), which owns the tables the app writes. `REVOKE UPDATE, DELETE` from a table's owner does not bind the owner, so it would be theatre. A `BEFORE UPDATE OR DELETE` row trigger and a `BEFORE TRUNCATE` statement trigger raise instead, and they bind every role, the owner included. If a separate, non-owning app role is introduced later, revoking its grants becomes an additional layer.
- **Agent internals are linked, not copied.** No `tool.*` Run event is copied into `audit_event`. An event about an Agent run names it, either as its subject (`agent_run.cancelled`) or as `details.agent_run_id` (`conversation.message_posted`, `research_session.message_posted`, `research_report.created`, `approval.decided`). `GET /api/v1/audit-events/{id}` adds the run's summary on demand: status, counts, tokens, `activity_summary`, and the path of its event stream. The run's own events stay in `agent_event`, under their retention.
- **Access rule.** An Invitee sees the Audit events they are the actor of. An **admin** sees every event, including system events with no user. Someone else's event is the same 404 as a missing one. There was no admin concept, so the smallest one is added: `app_user.is_admin`, default false, granted and revoked only by `fdi-admin grant-admin` / `revoke-admin`, like accounts themselves. It widens what the Audit log shows and gates nothing else. This is the first role-like flag that ADR-0002 deferred, not a role model. Admin grants are not themselves Audit events: they are operator CLI actions outside any request, and none of the four paths fits them.
- **History is backfilled once.** `fdi-audit backfill` copies `company_change`, `report_link_change`, `value_review`, decided `agent_approval`s, `extraction_run`, `agent_run`, `conversation` and `research_session` into `audit_event`. Each copy carries `(source_table, source_id)` under a unique constraint and a deterministic id (uuid5), so re-running it inserts nothing. It copies only rows from before the first event recorded live (or `--before`), so a change recorded both live and in its own table is never counted twice.

## Considered options

- **Write audit rows from an after-commit hook or the outbox.** Rejected. A crash between the commit and the hook loses the row, which is exactly the gap the Audit log must not have.
- **A view over the existing change tables.** Rejected. Half the actions (Workspace edits, schema publishes, cancellations, deletions) leave no row anywhere, and a deletion removes the very row such a view would read.
- **Copy every Run event.** Rejected. That multiplies the table by tool calls, duplicates `agent_event`, and outlives its retention. Linking keeps one source of truth.

## Consequences

- Every new mutating route must record its event or be allowlisted with a reason. CI fails otherwise. Each ticket in epic #90 that adds a mutation adds its `@audited` action.
- `audit_event` grows by one row per mutating request and is never pruned. Retention, if ever needed, is a migration that drops the trigger deliberately.
- The trigger means test fixtures and operators cannot "clean up" audit rows. A database reset is the only way to empty it.
