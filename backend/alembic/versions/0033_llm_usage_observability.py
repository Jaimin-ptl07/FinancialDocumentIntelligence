"""What each model call was, and the calls that failed (LLM observability O1,
#102; spec docs/superpowers/specs/2026-12-02-llm-observability-design.md sec 5.7)

`llm_usage_event` gains, all nullable so every older row stays valid:

* the call's `CallMeta`: `operation`, `prompt_name`, `prompt_version`,
  `prompt_hash`, `agent_task_id` (FK `agent_task`, ON DELETE SET NULL --
  activity retention may delete a task; its spend stays), `step`;
* what Azure served: `deployment`, `model_version` (`resp.model`, the model
  build), `finish_reason`, `tool_calls` (how many the reply asked for);
* `status` (`ok` | `failed`, NOT NULL DEFAULT 'ok') and `error_kind`: a call
  the model-call policy gave up on is now a row too, with its attempts and
  no tokens (Azure does not bill a failed request);
* `trace_id` / `span_id` (hex) of the call's `model.call` span, so a row
  joins its trace.

Indexes on `(trace_id)` and `(agent_run_id, operation)`.

Two views for operators. Neither stores or computes INR: prices are applied
at read time (`spend_report`), never in SQL.

* `v_llm_calls` -- the ledger joined to its Agent run (graph, status) and
  Agent task (specialist).
* `v_llm_operation_daily` -- per UTC day x operation x prompt_version x
  model_version: calls, failures, tokens, p50/p95 `duration_ms` of the calls
  that returned, and the share that needed a retry (`attempts > 1`). Rows
  before this revision group under a NULL operation.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

_TEXT_COLUMNS = (
    ("operation", 32), ("prompt_name", 64), ("prompt_hash", 12), ("deployment", 64),
    ("model_version", 64), ("finish_reason", 24), ("error_kind", 32), ("trace_id", 32),
    ("span_id", 16),
)
_INT_COLUMNS = ("prompt_version", "step", "tool_calls")

V_LLM_CALLS = """
CREATE VIEW v_llm_calls AS
SELECT e.id, e.created_at, e.source, e.operation, e.prompt_name, e.prompt_version,
       e.prompt_hash, e.status, e.error_kind, e.attempts, e.model, e.deployment,
       e.model_version, e.finish_reason, e.tool_calls, e.input_tokens, e.output_tokens,
       e.duration_ms, e.step, e.trace_id, e.span_id, e.doc_id, e.stage_run_id,
       e.api_job_id, e.correlation_id, COALESCE(e.user_id, r.user_id) AS user_id,
       e.agent_run_id, r.graph AS run_graph, r.status AS run_status,
       r.stop_reason AS run_stop_reason,
       e.agent_task_id, t.specialist AS task_specialist, t.status AS task_status
FROM llm_usage_event e
LEFT JOIN agent_run r ON r.id = e.agent_run_id
LEFT JOIN agent_task t ON t.id = e.agent_task_id
"""

V_LLM_OPERATION_DAILY = """
CREATE VIEW v_llm_operation_daily AS
SELECT (e.created_at AT TIME ZONE 'UTC')::date AS day,
       e.operation, e.prompt_version, e.model_version,
       count(*) AS calls,
       count(*) FILTER (WHERE e.status = 'failed') AS failures,
       COALESCE(sum(e.input_tokens), 0) AS input_tokens,
       COALESCE(sum(e.output_tokens), 0) AS output_tokens,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY e.duration_ms)
           FILTER (WHERE e.status = 'ok') AS p50_duration_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY e.duration_ms)
           FILTER (WHERE e.status = 'ok') AS p95_duration_ms,
       avg(CASE WHEN e.attempts > 1 THEN 1.0 ELSE 0.0 END) AS retry_rate
FROM llm_usage_event e
GROUP BY 1, 2, 3, 4
"""


def upgrade() -> None:
    for name, length in _TEXT_COLUMNS:
        op.add_column("llm_usage_event", sa.Column(name, sa.String(length), nullable=True))
    for name in _INT_COLUMNS:
        op.add_column("llm_usage_event", sa.Column(name, sa.Integer(), nullable=True))
    op.add_column("llm_usage_event", sa.Column(
        "agent_task_id", sa.String(36),
        sa.ForeignKey("agent_task.id", name="fk_llm_usage_event_agent_task_id",
                      ondelete="SET NULL"),
        nullable=True))
    op.add_column("llm_usage_event", sa.Column(
        "status", sa.String(16), server_default="ok", nullable=False))
    op.create_check_constraint("ck_llm_usage_event_status", "llm_usage_event",
                               "status IN ('ok','failed')")
    op.create_index("ix_llm_usage_event_trace", "llm_usage_event", ["trace_id"])
    op.create_index("ix_llm_usage_event_run_operation", "llm_usage_event",
                    ["agent_run_id", "operation"])
    op.execute(V_LLM_CALLS)
    op.execute(V_LLM_OPERATION_DAILY)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_llm_operation_daily")
    op.execute("DROP VIEW IF EXISTS v_llm_calls")
    op.drop_index("ix_llm_usage_event_run_operation", table_name="llm_usage_event")
    op.drop_index("ix_llm_usage_event_trace", table_name="llm_usage_event")
    op.drop_constraint("ck_llm_usage_event_status", "llm_usage_event", type_="check")
    op.drop_column("llm_usage_event", "status")
    op.drop_column("llm_usage_event", "agent_task_id")
    for name in _INT_COLUMNS:
        op.drop_column("llm_usage_event", name)
    for name, _length in _TEXT_COLUMNS:
        op.drop_column("llm_usage_event", name)
