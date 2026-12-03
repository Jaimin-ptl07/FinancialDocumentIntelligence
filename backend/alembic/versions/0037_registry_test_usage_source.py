"""The registry's "Test call" usage source (LLMOps Phase 2 R5, #121; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.5)

`llm_usage_event.source` gains `registry_test`: the one tiny completion an
admin sends to a model draft's deployment from the registry screen, so its
spend (and a failed row for a missing deployment) is told apart from product
spend. Upgrade only widens the check; downgrade deletes those rows first.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-03
"""

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

_BASE_SOURCES = (
    "'semantic_classify','fog_mapping','extract_document','ask_agent','eval_judge',"
    "'agent_supervisor','agent_research','agent_verification','agent_extraction',"
    "'agent_analytics','agent_comparison','agent_reporting',"
    "'eval_fog_mapping','eval_extract_document','eval_ask_agent','eval_agent_supervisor',"
    "'eval_agent_research','eval_agent_verification','eval_agent_extraction',"
    "'eval_agent_analytics','eval_agent_comparison','eval_agent_reporting'"
)
_OLD_SOURCES = f"source IN ({_BASE_SOURCES})"
_NEW_SOURCES = f"source IN ({_BASE_SOURCES},'registry_test')"


def upgrade() -> None:
    op.drop_constraint("ck_llm_usage_event_source", "llm_usage_event", type_="check")
    op.create_check_constraint("ck_llm_usage_event_source", "llm_usage_event", _NEW_SOURCES)


def downgrade() -> None:
    op.execute("DELETE FROM llm_usage_event WHERE source = 'registry_test'")
    op.drop_constraint("ck_llm_usage_event_source", "llm_usage_event", type_="check")
    op.create_check_constraint("ck_llm_usage_event_source", "llm_usage_event", _OLD_SOURCES)
