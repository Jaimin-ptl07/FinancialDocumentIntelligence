"""The one SQL expression that prices an LLM usage-ledger row (registry R3,
#119; spec sec 5.2 G6).

A row written since registry R2 carries `cost_usd`: what the call cost at its
model config's prices. An older row has none and is priced at the settings
prices, exactly as before (spec: "past rows keep today's settings-based
price"). Every reader that turns ledger rows into money -- the costing views,
an Agent run's cost, the daily spend cap, `fdi-agent costs` and the spend
alert -- sums this expression, so no two of them can price a row differently.
`fdi.pipeline.spend.cost_usd_expr` is the same expression, taking the cap's
prices; it lives here so the repository's costing reads can use it too.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import Numeric, func, literal
from sqlalchemy.sql.elements import ColumnElement

from fdi.platform.config import Settings
from fdi.platform.db.models import LlmUsageEvent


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
