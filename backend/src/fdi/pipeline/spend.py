"""Per-Invitee daily spend caps (S10 #39, design §16.2; CONTEXT.md: the primary
safeguard once the Gated demo becomes a Public demo).

What is capped is money: the INR an Invitee's Agent runs and Extraction
runs spend on Azure OpenAI today, priced from the LLM usage ledger by
`cost_usd_expr` (registry R3): each call at its model config's price, as the
ledger row records it; a row from before R2 at the configured token prices.
A cheap model is counted cheaply. The day is the same epoch-aligned UTC window the
rate limits use (fdi.platform.ratelimit), so every cap resets together at
00:00 UTC.

Two enforcement points:

* **At submit** (`admit_spend`): an Invitee whose spend has reached the cap
  is refused with `DailySpendExceeded` (the API's 429, reason
  `daily_cost_cap`) before anything is queued.
* **Mid-run**: what is left of the cap is converted to tokens at the DEAREST
  rate a call may be billed at -- the settings prices, every live model
  config's input and output price, and those of every model config retired
  in the last `RETIRED_PRICE_WINDOW_SECONDS`, whichever is highest -- and
  snapshotted onto the run's budget (`Budget.daily_allowance_tokens`). S6's
  budget check stops the run with `daily_spend_cap` when it runs out; the run
  ends `completed_partial` with its best answer, never mid-write.

  The bound: a run cannot spend past the cap at any price it can be billed
  at when it is submitted. The settings prices are always in the max because
  a registry outage serves the settings model (`fallback_versions`), billed
  at the settings prices, however cheap the live configs are. A config
  retired by an approval or a rollback counts too, for the resolver's
  longest staleness (`fdi.pipeline.llm_registry.RETIRED_PRICE_WINDOW_SECONDS`:
  10x its default 30 s refresh, 300 s): workers may keep pinning it until
  their cache refreshes, so a dearer config replaced a moment ago still
  sets the rate. (A resolver built with a longer refresh than the default
  would outlast that window; none is.) Spend itself is always counted at the
  price actually billed (`cost_usd_expr`); only the allowance is an
  estimate.

Runs that overlap share what was left when each was submitted, so overlap
can overshoot by at most one run's allowance; the concurrency limit (T7) is
what bounds that.

Spend made for nobody (pipeline stages) is not an Invitee's and is never
counted.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

import structlog
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from fdi.core.pricing import llm_cost_inr
from fdi.pipeline.llm_registry import RETIRED_PRICE_WINDOW_SECONDS
from fdi.platform.config import Settings
from fdi.platform.db.llm_registry_repository import LlmRegistryRepository
from fdi.platform.db.models import AgentRunRow, ApiJob, LlmUsageEvent
from fdi.platform.db.usage_cost import UsagePrices, usage_cost_usd

log = structlog.get_logger(__name__)

DAY_SECONDS: Final = 86_400


@dataclass(frozen=True)
class SpendCap:
    """A daily cap and the prices to apply it with. `cap_inr` 0 = no cap."""

    cap_inr: float
    input_usd_per_mtok: float
    output_usd_per_mtok: float
    usd_to_inr: float
    window_seconds: int = DAY_SECONDS
    # Registry R3: the dearest rate (USD per 1M tokens) a call may be billed
    # at, filled by `admit_spend` (`dearest_live_usd_per_mtok`). None: the
    # dearer of the settings prices above.
    dearest_usd_per_mtok: float | None = None

    @staticmethod
    def from_settings(settings: Settings) -> SpendCap:
        return SpendCap(
            cap_inr=settings.daily_cost_cap_inr,
            input_usd_per_mtok=settings.llm_input_cost_per_mtok_usd,
            output_usd_per_mtok=settings.llm_output_cost_per_mtok_usd,
            usd_to_inr=settings.usd_to_inr_rate,
            window_seconds=settings.rate_limit_window_seconds,
        )

    @property
    def enabled(self) -> bool:
        return self.cap_inr > 0

    @property
    def usage_prices(self) -> UsagePrices:
        """The settings prices a ledger row without `cost_usd` is priced at."""
        return UsagePrices(self.input_usd_per_mtok, self.output_usd_per_mtok)

    def inr(self, input_tokens: int, output_tokens: int) -> float:
        """Tokens at the settings prices (a legacy ledger row's price)."""
        return llm_cost_inr(input_tokens, output_tokens,
                            input_usd_per_mtok=self.input_usd_per_mtok,
                            output_usd_per_mtok=self.output_usd_per_mtok,
                            usd_to_inr=self.usd_to_inr)

    def tokens_for(self, inr: float) -> int:
        """How many tokens `inr` buys at the dearest rate -- see the module
        docstring for what that bounds and what it does not."""
        usd = self.dearest_usd_per_mtok
        if usd is None:
            usd = max(self.input_usd_per_mtok, self.output_usd_per_mtok)
        dearest = usd * self.usd_to_inr
        if dearest <= 0:
            return 2**31 - 1
        return max(math.floor(inr * 1_000_000 / dearest), 0)

    def window(self, now: datetime) -> tuple[datetime, int]:
        """(start of the current window, seconds until it resets)."""
        epoch = now.timestamp()
        start = math.floor(epoch / self.window_seconds) * self.window_seconds
        reset = max(math.ceil(start + self.window_seconds - epoch), 1)
        return datetime.fromtimestamp(start, tz=UTC), reset


def cost_usd_expr(e: type[LlmUsageEvent], prices: SpendCap) -> ColumnElement[Decimal]:
    """A ledger row's USD cost: `coalesce(cost_usd, (input_tokens*in +
    output_tokens*out) / 1e6)` at `prices`' settings prices. The one pricing
    expression (`fdi.platform.db.usage_cost`): every reader sums it."""
    return usage_cost_usd(e, prices.usage_prices)


def dearest_live_usd_per_mtok(live: Mapping[str, Any], prices: SpendCap, *,
                              recently_retired: Iterable[Any] = ()) -> float:
    """The dearest rate (USD per 1M tokens) a call may be billed at: the
    settings prices, every live model config's
    (`LlmRegistryRepository.live_models()`) input and output price, and those
    of the configs in `recently_retired` (retired within the resolver's
    staleness window, which workers may still pin). The settings prices
    always count: an Operation without a live config, a config missing a
    price (the resolver prices it at settings) and a registry outage
    (`fallback_versions`) all bill at them."""
    dearest = max(prices.input_usd_per_mtok, prices.output_usd_per_mtok)
    for row in itertools.chain(live.values(), recently_retired):
        for price in (row.input_usd_per_mtok, row.output_usd_per_mtok):
            if price is not None:
                dearest = max(dearest, float(price))
    return dearest


@dataclass(frozen=True)
class SpendToday:
    """One Invitee's spend in the current window, as they are shown it."""

    cap_inr: float
    spent_inr: float
    input_tokens: int
    output_tokens: int
    calls: int
    window_start: datetime
    reset_seconds: int

    @property
    def remaining_inr(self) -> float:
        return max(self.cap_inr - self.spent_inr, 0.0)

    @property
    def exhausted(self) -> bool:
        return self.cap_inr > 0 and self.spent_inr >= self.cap_inr


class DailySpendExceeded(Exception):
    """The Invitee has spent their daily cap; nothing more is queued today."""

    def __init__(self, today: SpendToday) -> None:
        self.today = today
        super().__init__(
            f"Daily spend limit reached: INR {today.spent_inr:.2f} of INR {today.cap_inr:.2f}. "
            f"It resets in {today.reset_seconds} seconds.")


async def spend_today(session: AsyncSession, user_id: str, cap: SpendCap, *,
                      now: datetime | None = None) -> SpendToday:
    """What `user_id` has spent in the current window: usage rows stamped
    with them (S10 onward) plus older rows reached through their Agent run or
    API job."""
    start, reset = cap.window(now or datetime.now(UTC))
    e = LlmUsageEvent
    owner = or_(
        e.user_id == user_id,
        and_(e.user_id.is_(None), or_(AgentRunRow.user_id == user_id,
                                      ApiJob.user_id == user_id)),
    )
    row = (await session.execute(
        select(func.coalesce(func.sum(e.input_tokens), 0),
               func.coalesce(func.sum(e.output_tokens), 0), func.count(e.id),
               func.coalesce(func.sum(cost_usd_expr(e, cap)), 0))
        .select_from(e)
        .outerjoin(AgentRunRow, AgentRunRow.id == e.agent_run_id)
        .outerjoin(ApiJob, ApiJob.id == e.api_job_id)
        .where(e.created_at >= start, owner)
    )).one()
    input_tokens, output_tokens, calls = int(row[0]), int(row[1]), int(row[2])
    spent_inr = round(float(row[3]) * cap.usd_to_inr, 4)
    return SpendToday(cap_inr=cap.cap_inr, spent_inr=spent_inr,
                      input_tokens=input_tokens, output_tokens=output_tokens, calls=calls,
                      window_start=start, reset_seconds=reset)


async def admit_spend(session: AsyncSession, user_id: str, cap: SpendCap | None, *,
                      now: datetime | None = None) -> int | None:
    """Admit new work for `user_id` under their cap: the token allowance the
    work may spend (None when there is no cap), or `DailySpendExceeded`."""
    if cap is None or not cap.enabled:
        return None
    try:
        async with session.begin_nested():  # a failed read must not abort the submit
            repo = LlmRegistryRepository(session)
            live = await repo.live_models()
            retired = await repo.models_retired_since(RETIRED_PRICE_WINDOW_SECONDS)
    except SQLAlchemyError as exc:
        log.warning("spend.registry_unreadable", error=repr(exc))
        live, retired = {}, []  # the settings prices
    cap = replace(cap, dearest_usd_per_mtok=dearest_live_usd_per_mtok(
        live, cap, recently_retired=retired))
    today = await spend_today(session, user_id, cap, now=now)
    allowance = cap.tokens_for(today.remaining_inr)
    if today.exhausted or allowance < 1:
        raise DailySpendExceeded(today)
    return allowance
