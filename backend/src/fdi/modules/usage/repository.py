"""The one SQL expression that prices an LLM usage-ledger row (registry R3,
#119; spec sec 5.2 G6).

A row written since registry R2 carries `cost_usd`: what the call cost at its
model config's prices. An older row has none and is priced at the settings
prices, exactly as before (spec: "past rows keep today's settings-based
price"). Every reader that turns ledger rows into money -- the costing views,
an Agent run's cost, the daily spend cap, `fdi-agent costs` and the spend
alert -- sums this expression, so no two of them can price a row differently.
`fdi.modules.usage.service.cost_usd_expr` is the same expression, taking the cap's
prices; it lives here so the repository's costing reads can use it too.

It is also the usage ledger's writer (R3.3/R3.6): `UsageRepository.record_llm_usage`
writes one `llm_usage_event` row. Every model call's row goes through it,
so a caller that bills (the registry's test call, `record_llm_call`) needs
the usage repository only.

And the per-Invitee daily quotas (productionization T7): `DailyQuota`, a
fixed-window counter per (bucket, user, window) in `daily_quota`. Windows are
aligned to the epoch, so with the default 86400 s every quota resets together
at 00:00 UTC -- one reset time an operator can state. A fixed window, not a
sliding one: an Invitee can spend a full quota just before the reset and
another just after, still bounded and simpler to explain than a sliding log.
A refused request is never counted, so retrying past the cap does not push the
reset away and `remaining` never goes negative.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import Numeric, and_, delete, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from fdi.core.config import Settings
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.jobs.models import ApiJob
from fdi.modules.usage.models import DailyQuotaCount, LlmUsageEvent, OcrUsageEvent
from fdi.shared.llm.call import CallMeta

# llm_usage_event.status (migration 0033).
CALL_OK: Final = "ok"
CALL_FAILED: Final = "failed"
# How long a quota window's row is kept once the window has started.
QUOTA_RETENTION: Final = timedelta(days=7)


@dataclass(frozen=True)
class UsagePrices:
    """The settings prices (USD per 1M tokens) a legacy row is priced at."""

    input_usd_per_mtok: float
    output_usd_per_mtok: float

    @staticmethod
    def from_settings(settings: Settings) -> UsagePrices:
        return UsagePrices(settings.llm_input_cost_per_mtok_usd,
                           settings.llm_output_cost_per_mtok_usd)


def _usd(price: float) -> ColumnElement[Decimal]:
    # numeric, not double precision: the legacy branch stays exact and the
    # coalesce with the numeric(14,8) column stays numeric.
    return literal(Decimal(str(price)), Numeric(18, 8))


def usage_cost_usd(e: type[LlmUsageEvent], prices: UsagePrices) -> ColumnElement[Decimal]:
    """`coalesce(cost_usd, (input_tokens*in + output_tokens*out) / 1e6)`."""
    legacy = (e.input_tokens * _usd(prices.input_usd_per_mtok)
              + e.output_tokens * _usd(prices.output_usd_per_mtok)) / literal(
                  Decimal(1_000_000), Numeric(18, 0))
    return func.coalesce(e.cost_usd, legacy, type_=Numeric(24, 8))


def ocr_counted(read_id: ColumnElement[str]) -> ColumnElement[bool]:
    """Whether the OCR read with this id is in the ledger, for a query of another module."""
    return select(OcrUsageEvent.id).where(OcrUsageEvent.id == read_id).exists()


class UsageRepository:
    """Writes the usage ledger (`llm_usage_event`, `ocr_usage_event`) and reads
    an owner's spend from it. Other modules write the ledger only through it
    (R10.1): documents records OCR usage and detaches a Report's rows here."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def owner_usage_since(
        self, user_id: str, start: datetime, *, prices: UsagePrices
    ) -> tuple[Any, ...]:
        """(input tokens, output tokens, calls, USD cost) of `user_id`'s
        ledger rows since `start`: rows stamped with them (S10 onward) plus
        older rows reached through their Agent run or API job (read joins
        on `agent_run` and `api_job`, Option 1; R3.6)."""
        e = LlmUsageEvent
        owner = or_(
            e.user_id == user_id,
            and_(e.user_id.is_(None), or_(AgentRunRow.user_id == user_id,
                                          ApiJob.user_id == user_id)),
        )
        row = (await self._s.execute(
            select(func.coalesce(func.sum(e.input_tokens), 0),
                   func.coalesce(func.sum(e.output_tokens), 0), func.count(e.id),
                   func.coalesce(func.sum(usage_cost_usd(e, prices)), 0))
            .select_from(e)
            .outerjoin(AgentRunRow, AgentRunRow.id == e.agent_run_id)
            .outerjoin(ApiJob, ApiJob.id == e.api_job_id)
            .where(e.created_at >= start, owner)
        )).one()
        return tuple(row)

    async def record_llm_usage(
        self,
        id: str,
        *,
        doc_id: str | None,
        stage_run_id: str | None,
        source: str,
        correlation_id: str | None,
        model: str,
        input_tokens: int,
        output_tokens: int,
        duration_ms: int,
        api_job_id: str | None = None,
        agent_run_id: str | None = None,
        user_id: str | None = None,
        attempts: int = 1,
        meta: CallMeta | None = None,
        deployment: str | None = None,
        model_version: str | None = None,
        finish_reason: str | None = None,
        tool_calls: int | None = None,
        status: str = CALL_OK,
        error_kind: str | None = None,
        trace_id: str | None = None,
        span_id: str | None = None,
        model_config_version: int | None = None,
        cost_usd: Decimal | float | None = None,
    ) -> None:
        """One ledger row. `meta` says what the call was (LLM observability
        O1); an Agent run's call must state it -- a row the per-operation
        views cannot place is refused here, not discovered in a dashboard."""
        if meta is None and source.startswith("agent_"):
            raise ValueError(f"an Agent run's model call ({source}) must record its CallMeta")
        if status not in (CALL_OK, CALL_FAILED):
            raise ValueError(f"not a call status: {status!r}")
        self._s.add(
            LlmUsageEvent(
                id=id, doc_id=doc_id, stage_run_id=stage_run_id, source=source,
                correlation_id=correlation_id, api_job_id=api_job_id,
                agent_run_id=agent_run_id, user_id=user_id, model=model,
                input_tokens=input_tokens, output_tokens=output_tokens,
                duration_ms=duration_ms, attempts=attempts,
                operation=meta.operation.value if meta else None,
                prompt_name=meta.prompt_name if meta else None,
                prompt_version=meta.prompt_version if meta else None,
                prompt_hash=meta.prompt_hash if meta else None,
                agent_task_id=meta.task_id if meta else None,
                step=meta.step if meta else None,
                deployment=deployment, model_version=model_version,
                finish_reason=finish_reason, tool_calls=tool_calls, status=status,
                error_kind=error_kind[:32] if error_kind else None,
                trace_id=trace_id, span_id=span_id,
                model_config_version=model_config_version,
                cost_usd=None if cost_usd is None else Decimal(str(cost_usd)),
            )
        )
        await self._s.flush()

    async def record_ocr_usage(
        self,
        id: str,
        *,
        doc_id: str,
        stage_run_id: str,
        correlation_id: str | None,
        page_count: int,
        azure_model: str,
        duration_ms: int,
        uncertain: bool = False,
    ) -> None:
        """One billed OCR read (costing feature), flushed on the caller's
        session. Moved verbatim from documents' `RegistryRepository` (R10.1)."""
        self._s.add(
            OcrUsageEvent(
                id=id, doc_id=doc_id, stage_run_id=stage_run_id,
                correlation_id=correlation_id, page_count=page_count,
                azure_model=azure_model, duration_ms=duration_ms, uncertain=uncertain,
            )
        )
        await self._s.flush()

    async def ocr_pages(self, id: str) -> int | None:
        """The pages this read was counted with, or None if it was not counted."""
        pages: int | None = await self._s.scalar(
            select(OcrUsageEvent.page_count).where(OcrUsageEvent.id == id))
        return pages

    async def confirm_ocr_usage(self, id: str, *, page_count: int) -> None:
        """The result of an uncertain charge has come, with its real number of pages."""
        await self._s.execute(
            update(OcrUsageEvent)
            .where(OcrUsageEvent.id == id, OcrUsageEvent.uncertain)
            .values(page_count=page_count, uncertain=False)
            .execution_options(synchronize_session=False))

    async def detach_from_document(self, doc_id: str) -> None:
        """Before a Report and its steps are deleted: its usage rows stay, without saying
        whose they were. The money was spent, so no total, and no Invitee's daily spend,
        may shrink by a deletion."""
        for event in (OcrUsageEvent, LlmUsageEvent):
            await self._s.execute(
                update(event).where(event.doc_id == doc_id)
                .values(doc_id=None, stage_run_id=None)
                .execution_options(synchronize_session=False))


@dataclass(frozen=True)
class QuotaState:
    """One quota decision, in the units the caller is told: `reset_seconds`
    is a whole number of seconds until the window rolls over, at least 1.
    `window_start` names the window a refund has to go back to."""

    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int
    window_start: datetime


def quota_window(moment: datetime, window_seconds: int) -> tuple[datetime, datetime]:
    """The (start, end) of the epoch-aligned window holding `moment`."""
    n = math.floor(moment.timestamp() / window_seconds)
    start = datetime.fromtimestamp(n * window_seconds, UTC)
    return start, start + timedelta(seconds=window_seconds)


class DailyQuota:
    """Each call is its own short transaction, so a unit stays spent whatever
    becomes of the caller's. Time is the database's: every API process then
    agrees on where a window ends.

    `session_factory` must not share a connection pool with the caller: a
    request is admitted while it holds a connection of its own, and enough of
    them would wait on each other for a second one."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], *, window_seconds: int
    ) -> None:
        self._sessions = session_factory
        self._window = window_seconds

    async def consume(self, bucket: str, user_id: str, limit: int) -> QuotaState:
        """Spend one unit of `user_id`'s `bucket` quota if any is left."""
        async with self._sessions.begin() as session:
            now = await self._now(session)
            start, end = quota_window(now, self._window)
            count = None
            # The upsert's WHERE guards only an existing row, not the first one.
            if limit > 0:
                spend = insert(DailyQuotaCount).values(
                    bucket=bucket, user_id=user_id, window_start=start, count=1
                )
                count = await session.scalar(
                    spend.on_conflict_do_update(
                        index_elements=["bucket", "user_id", "window_start"],
                        set_={"count": DailyQuotaCount.count + 1},
                        where=DailyQuotaCount.count < limit,
                    ).returning(DailyQuotaCount.count)
                )
        return QuotaState(
            allowed=count is not None,
            limit=limit,
            remaining=0 if count is None else limit - count,
            reset_seconds=max(math.ceil((end - now).total_seconds()), 1),
            window_start=start,
        )

    async def refund(self, bucket: str, user_id: str, *, window_start: datetime) -> None:
        """Give back one unit -- for work that was admitted but never happened
        -- to the window it was spent in (the spent `QuotaState`'s), which may
        no longer be the current one."""
        async with self._sessions.begin() as session:
            await session.execute(
                update(DailyQuotaCount)
                .where(
                    DailyQuotaCount.bucket == bucket,
                    DailyQuotaCount.user_id == user_id,
                    DailyQuotaCount.window_start == window_start,
                    DailyQuotaCount.count > 0,
                )
                .values(count=DailyQuotaCount.count - 1)
            )

    async def purge(self) -> None:
        """Delete the windows past `QUOTA_RETENTION`, never the current one."""
        keep = max(QUOTA_RETENTION, timedelta(seconds=self._window))
        async with self._sessions.begin() as session:
            await session.execute(
                delete(DailyQuotaCount).where(DailyQuotaCount.window_start < func.now() - keep)
            )

    @staticmethod
    async def _now(session: AsyncSession) -> datetime:
        return (await session.execute(select(func.now()))).scalar_one()
