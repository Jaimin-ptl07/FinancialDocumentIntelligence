"""usage: spend caps, rate-limit counters and cost attribution (S10 #39, registry R3).

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `router` directly).
"""

from fdi.modules.usage.infrastructure.redis_counters import DailyQuota, QuotaState
from fdi.modules.usage.repository import (
    CALL_FAILED,
    CALL_OK,
    UsagePrices,
    UsageRepository,
    usage_cost_usd,
)
from fdi.modules.usage.service import (
    DailySpendExceeded,
    SpendCap,
    SpendToday,
    admit_spend,
    cost_usd_expr,
    dearest_live_usd_per_mtok,
    spend_today,
)

__all__ = [
    "CALL_FAILED",
    "CALL_OK",
    "DailyQuota",
    "DailySpendExceeded",
    "QuotaState",
    "SpendCap",
    "SpendToday",
    "UsagePrices",
    "UsageRepository",
    "admit_spend",
    "cost_usd_expr",
    "dearest_live_usd_per_mtok",
    "spend_today",
    "usage_cost_usd",
]
