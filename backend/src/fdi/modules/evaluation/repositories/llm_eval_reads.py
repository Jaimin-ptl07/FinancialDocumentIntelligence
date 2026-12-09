"""The `llm_eval` job's reads of other modules' rows (Option 1, Task 18 fix round 1):
the LLM usage ledger (usage), the eval's child API jobs (jobs) and their Agent
runs (agents). SELECTs only -- the job writes those rows through their owners'
public services (`RegistryRepository.record_llm_call`, `JobRepository`,
`AgentRunService`). Every statement is the one the job ran inline before, in
the caller's session and in the same order; the caller owns the transaction."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.agents.domain.runtime import RunStatus
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.jobs.models import ApiJob
from fdi.modules.llmops.domain.gate import LLM_EVAL_JOB
from fdi.modules.research import SUPERVISOR_GRAPH
from fdi.modules.usage import UsagePrices, usage_cost_usd
from fdi.modules.usage.models import LlmUsageEvent


def usage_of_agent_runs(run_ids: Sequence[str]) -> ColumnElement[bool]:
    """Ledger rows made by these Agent runs (the S1 draft side's runs)."""
    return LlmUsageEvent.agent_run_id.in_(run_ids)


def usage_of_api_job(api_job_id: str | None) -> ColumnElement[bool]:
    """Ledger rows billed to this API job (the FOG eval's own job)."""
    return LlmUsageEvent.api_job_id == api_job_id


class LlmEvalReadRepository:
    """The eval job's SELECTs over the ledger, its child jobs and their runs.
    The caller owns the transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def recent_item_costs_usd(self, kind: str, *, prices: UsagePrices,
                                    fog_stage: str, limit: int) -> list[Any]:
        """USD per recent item: each of the latest `limit` completed supervisor
        runs (S1), or each of the latest `fog_stage` stage runs (FOG)."""
        e = LlmUsageEvent
        cost = func.sum(usage_cost_usd(e, prices))
        if kind == "s1":
            stmt = (select(cost).select_from(e)
                    .join(AgentRunRow, AgentRunRow.id == e.agent_run_id)
                    .where(AgentRunRow.graph == SUPERVISOR_GRAPH,
                           AgentRunRow.status == RunStatus.COMPLETED.value)
                    .group_by(e.agent_run_id).order_by(func.max(e.created_at).desc())
                    .limit(limit))
        else:
            stmt = (select(cost).where(e.source == fog_stage, e.stage_run_id.is_not(None))
                    .group_by(e.stage_run_id).order_by(func.max(e.created_at).desc())
                    .limit(limit))
        return list((await self._s.execute(stmt)).scalars())

    async def exercising_usage_id(self, scope: ColumnElement[bool], operation: str,
                                  kind: Literal["prompt", "model"], draft: Any) -> str | None:
        """One ledger row in `scope` for `operation` made with the draft prompt's
        name and version (a prompt draft) or the draft model config's version (a
        model draft), or None."""
        e = LlmUsageEvent
        which = (and_(e.prompt_name == draft.prompt_name, e.prompt_version == draft.version)
                 if kind == "prompt" else e.model_config_version == draft.version)
        return (await self._s.scalars(select(e.id).where(
            scope, e.operation == operation, which).limit(1))).first()

    async def first_child_job(self, eval_id: str, side: str, item_id: str) -> ApiJob | None:
        """The first child `llm_eval` job of eval `eval_id` for (side, item)."""
        return (await self._s.scalars(select(ApiJob).where(
            ApiJob.kind == LLM_EVAL_JOB, ApiJob.params["eval_id"].astext == eval_id,
            ApiJob.params["side"].astext == side, ApiJob.params["item_id"].astext == item_id,
        ).order_by(ApiJob.created_at).limit(1))).first()

    async def run_id_of_job(self, api_job_id: str) -> str | None:
        """The id of the Agent run that serves API job `api_job_id`, or None."""
        return (await self._s.scalars(select(AgentRunRow.id).where(
            AgentRunRow.api_job_id == api_job_id))).first()

    async def child_job_ids(self, eval_id: str) -> list[str]:
        """Every child `llm_eval` job any delivery of eval `eval_id` made."""
        return list((await self._s.scalars(select(ApiJob.id).where(
            ApiJob.kind == LLM_EVAL_JOB, ApiJob.params["eval_id"].astext == eval_id))).all())

    async def cost_usd(self, api_job_ids: Sequence[str], prices: UsagePrices) -> Any:
        """USD billed to these API jobs (0 when none)."""
        e = LlmUsageEvent
        return (await self._s.execute(select(func.coalesce(
            func.sum(usage_cost_usd(e, prices)), 0)).where(
                e.api_job_id.in_(api_job_ids)))).scalar_one()
