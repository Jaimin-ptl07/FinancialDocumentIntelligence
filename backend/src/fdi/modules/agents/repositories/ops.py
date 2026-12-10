"""The reads operating the agent system makes of other modules' tables (S10 #39,
design §13.5, §16.2): the outbox backlog (jobs), the model-call ledger (usage, joined
with agents' runs for the spend views) and the code-drafted prompt versions (llmops).

Read-only joins on those modules' models (Option 1). Each statement is the one
`fdi.modules.agents.runtime.ops` ran inline before the module move; the alerts, the
retention sweep and the spend report there call these instead, on the same session,
in the same order.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Row, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.agents.models import AgentRunRow
from fdi.modules.jobs.models import OutboxEventRow
from fdi.modules.llmops.models import PromptVersionRow
from fdi.modules.usage import SpendCap, cost_usd_expr
from fdi.modules.usage.models import LlmUsageEvent


class AgentOpsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def outbox_backlog(self) -> tuple[int | None, datetime | None]:
        """(unsent outbox rows, the oldest one's `created_at`)."""
        unsent, oldest = (await self._s.execute(
            select(func.count(OutboxEventRow.id), func.min(OutboxEventRow.created_at))
            .where(OutboxEventRow.published_at.is_(None)))).one()
        return unsent, oldest

    async def spend_usd_since(self, prices: SpendCap, start: datetime) -> Decimal:
        """Every ledger row's USD cost since `start`, summed."""
        usd: Decimal = (await self._s.execute(
            select(func.coalesce(func.sum(cost_usd_expr(LlmUsageEvent, prices)), 0))
            .where(LlmUsageEvent.created_at >= start))).scalar_one()
        return usd

    async def code_drafts(self) -> list[Row[tuple[str, str | None]]]:
        """(prompt name, code revision) of every prompt version the code drafted
        that no one has approved yet, by name."""
        return list((await self._s.execute(
            select(PromptVersionRow.prompt_name, PromptVersionRow.code_revision)
            .where(PromptVersionRow.status == "draft", PromptVersionRow.origin == "code")
            .order_by(PromptVersionRow.prompt_name))).all())

    async def call_counts(self, since: datetime) -> tuple[int | None, int | None, int | None]:
        """(model calls, failed calls, calls that needed a retry) since `since`."""
        e = LlmUsageEvent
        calls, failed, retried = (await self._s.execute(
            select(func.count(e.id),
                   func.count(e.id).filter(e.status == "failed"),
                   func.count(e.id).filter(e.attempts > 1))
            .where(e.created_at >= since))).one()
        return calls, failed, retried

    async def spend_by_day_and_owner(self, prices: SpendCap,
                                     since: datetime) -> list[Row[tuple[Any, ...]]]:
        """(day, owner, calls, input tokens, output tokens, USD) per day and owner
        since `since`; the owner is the call's Invitee, else its Agent run's."""
        e = LlmUsageEvent
        day = func.to_char(func.date_trunc("day", e.created_at), "YYYY-MM-DD")
        owner = func.coalesce(e.user_id, AgentRunRow.user_id)
        cost = cost_usd_expr(e, prices)
        return list((await self._s.execute(
            select(day, owner, func.count(e.id), func.sum(e.input_tokens),
                   func.sum(e.output_tokens), func.sum(cost))
            .select_from(e).outerjoin(AgentRunRow, AgentRunRow.id == e.agent_run_id)
            .where(e.created_at >= since).group_by(day, owner).order_by(day, owner))).all())

    async def agent_spend_usd_since(self, prices: SpendCap, since: datetime) -> Decimal:
        """The USD cost of the ledger rows Agent runs made since `since`, summed."""
        e = LlmUsageEvent
        cost = cost_usd_expr(e, prices)
        usd: Decimal = (await self._s.execute(
            select(func.coalesce(func.sum(cost), 0))
            .where(e.created_at >= since, e.agent_run_id.is_not(None)))).scalar_one()
        return usd
