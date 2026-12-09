"""usage: spend caps, rate-limit counters and cost attribution (S10 #39, registry R3).

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `router` directly).

The names load on first use (PEP 562, the default template since R12.1; retrofitted
in Task 19), not when the package is imported, so importing a submodule (its
`domain`, its `models`) never pulls in the whole module.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fdi.modules.usage.infrastructure.redis_counters import (
        DailyQuota,
        QuotaState,
    )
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

_EXPORTS: dict[str, str] = {
    "DailyQuota": "fdi.modules.usage.infrastructure.redis_counters",
    "QuotaState": "fdi.modules.usage.infrastructure.redis_counters",
    "CALL_FAILED": "fdi.modules.usage.repository",
    "CALL_OK": "fdi.modules.usage.repository",
    "UsagePrices": "fdi.modules.usage.repository",
    "UsageRepository": "fdi.modules.usage.repository",
    "usage_cost_usd": "fdi.modules.usage.repository",
    "DailySpendExceeded": "fdi.modules.usage.service",
    "SpendCap": "fdi.modules.usage.service",
    "SpendToday": "fdi.modules.usage.service",
    "admit_spend": "fdi.modules.usage.service",
    "cost_usd_expr": "fdi.modules.usage.service",
    "dearest_live_usd_per_mtok": "fdi.modules.usage.service",
    "spend_today": "fdi.modules.usage.service",
}


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The public names even before first use (`dir()` would otherwise miss them)."""
    return sorted(set(globals()) | set(__all__))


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
