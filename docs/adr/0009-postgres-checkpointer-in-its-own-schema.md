---
status: accepted
---

# The LangGraph checkpointer lives in its own Postgres schema, on psycopg beside asyncpg

An Agent run's graph state is stored only by LangGraph's official async Postgres checkpointer (`langgraph-checkpoint-postgres`). It lives in our Postgres, in a schema of its own, `langgraph`. Its application record lives only in `agent_run` and its sibling tables. The two never duplicate each other (design §5.3). This decides the design's ADR-005 for S6 (#35).

## Decisions

- **Its own schema.**
  - The saver's tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes` and `checkpoint_migrations`) are created in the `langgraph` schema. Its sessions pin `search_path` through `options=-c search_path=langgraph` (`fdi.platform.checkpoint.checkpoint_conninfo`).
  - Alembic only ever sees `public`, so autogenerate and our migrations never touch the checkpoint tables, and the saver's own migrations never touch ours.
- **Created by a deploy step, never at task start.**
  - `fdi-agent setup-checkpoints` creates the schema and runs the saver's `setup()`. Compose's `migrate` service runs it after `alembic upgrade head`, and it is idempotent.
  - It is not run at task start because the saver's migrations build indexes `CONCURRENTLY`, which two workers starting together must not race on.
  - A worker that finds the tables missing fails the run with an error naming the step. It never creates them.
- **psycopg 3 for the checkpointer only.**
  - The official saver requires psycopg. Application data stays on asyncpg via SQLAlchemy.
  - The connection is opened inside each task's event loop and closed with it, the same one-loop-per-task rule as the engine. It runs with autocommit and no prepared statements, so a transaction-mode pgbouncer cannot break it.
  - psycopg's async driver needs a selector event loop. That is Linux's default. On Windows (development only) the agent task and `fdi-agent` run on one explicitly (`run_coroutine`), and so do the S6 integration tests, through pytest-asyncio's per-directory loop-factory hook.
- **One thread per Agent run (thread id = run id).** Conversation memory across runs is S7's, loaded from conversation tables, never from another run's checkpoints.
- **What goes into graph state, and what stays out.**
  - State holds the tool calls each step made (names, ids, arguments) and the final answer.
  - Tool results stay out. They are on `agent_tool_invocation`, replayed into the model's messages by the graph.
  - A test runs a 200 kB tool result and asserts it is absent from the checkpoint.
- **Retention.**
  - A finished run's checkpoints are deleted after `FDI_AGENT_CHECKPOINT_RETENTION_DAYS` (default 14) by the relay, or by `fdi-agent purge-checkpoints`, and `agent_run.checkpoint_purged_at` records it.
  - The run, its events and its tool audit are kept, because they are the audit.
  - A purged failed run can no longer be resumed, and the API says so.

## Considered Options

- **Own schema in the same database** (chosen).
- **The `public` schema.** It is simpler to connect, but Alembic would see four tables it does not own, and the saver's `setup()` would run in our migration space.
- **A separate database.** It has the cleanest isolation, but a second set of credentials and backups, and a run's record and its state could no longer be inspected together.
- **An asyncpg-based third-party saver.** It would mean one driver, but it is not the maintained implementation whose resume semantics we pinned.

## Consequences

- Deploy has two schema steps, and `migrate` runs both.
- Each agent task opens one extra Postgres connection (psycopg) for its lifetime.
