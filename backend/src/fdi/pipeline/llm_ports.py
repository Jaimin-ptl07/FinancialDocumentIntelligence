"""The prompt and model registry's ports (ruling R21.1).

`UsageLedger` is what the registry's admin test call needs from the usage
ledger: one write. llmops sits below usage in the module order, so it names
this Protocol and never usage's repository; usage's `UsageRepository`
satisfies it structurally, and the composition root (`fdi.api.app`'s
lifespan) wires it in as `app.state.usage_ledger`, a factory taking the
request's session -- so the ledger row commits with the route's Audit
event, in one transaction, exactly as before.
"""

from collections.abc import Callable
from decimal import Decimal
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.llm_call import CallMeta


class UsageLedger(Protocol):
    """Writes one `llm_usage_event` row (flushes; the caller commits)."""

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
        user_id: str | None = None,
        attempts: int = 1,
        meta: CallMeta | None = None,
        deployment: str | None = None,
        model_version: str | None = None,
        finish_reason: str | None = None,
        tool_calls: int | None = None,
        status: str = "ok",
        error_kind: str | None = None,
        trace_id: str | None = None,
        span_id: str | None = None,
        model_config_version: int | None = None,
        cost_usd: Decimal | float | None = None,
    ) -> None: ...


# A ledger bound to the caller's session: `UsageRepository` is one.
UsageLedgerFactory = Callable[[AsyncSession], UsageLedger]
