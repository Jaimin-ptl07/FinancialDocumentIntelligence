"""What recorded model calls would cost with the models in use now (E2 spec §5.2). Pure."""

from collections.abc import Collection, Mapping
from typing import Final, cast

from fdi.modules.documents.repositories.registry import CallCost
from fdi.modules.documents.services.retry_cost import StepCost, Usual
from fdi.modules.llmops import PinnedVersions
from fdi.modules.usage import UsagePrices
from fdi.shared.llm.call import Operation
from fdi.shared.llm.pricing import llm_cost_usd

_OPERATIONS: Final = {
    "semantic": Operation.SEMANTIC_CLASSIFY, "fog_mapping": Operation.FOG_MAPPING}

# The version of every model in an outage's pin (`llmops`, `degraded_versions`).
_STANDS_IN: Final = 0


def live_prices(
    keys: Mapping[str, object], settings: UsagePrices
) -> dict[str, UsagePrices | None]:
    """By model step. `settings`: the prices of the model that a worker uses where the
    registry names none. None if a price is missing: the registry reads that as 0.

    Empty while the registry cannot be read: what it pins then only stands in for the
    models in use."""
    pinned = cast("PinnedVersions | None", keys.get("llm_pinned"))
    if pinned is not None and any(m.version == _STANDS_IN for m in pinned.models.values()):
        return {}
    prices: dict[str, UsagePrices | None] = {}
    for step, operation in _OPERATIONS.items():
        model = pinned.model(operation) if pinned is not None else None
        price = settings if model is None else UsagePrices(
            model.input_usd_per_mtok, model.output_usd_per_mtok)
        known = price.input_usd_per_mtok > 0 and price.output_usd_per_mtok > 0
        prices[step] = price if known else None
    return prices


def step_cost(costs: Collection[CallCost], live: UsagePrices, usd_to_inr: float) -> StepCost | None:
    """Of the calls made for some results, each result at what it cost or at what the same
    tokens cost now, whichever is more. None if that says nothing."""
    each = [max(cost["cost_usd"], _now(cost, live)) * usd_to_inr for cost in costs]
    total = sum(each)
    if not total:
        return None
    recorded = sum(cost["cost_usd"] for cost in costs) * usd_to_inr
    return StepCost(full_inr=max(each), calls=sum(cost["calls"] for cost in costs),
                    all_inr=total, dearer=total > recorded + _ROUNDING)


def usual_cost(costs: Collection[CallCost], live: UsagePrices, usd_to_inr: float) -> Usual | None:
    cost = step_cost(costs, live, usd_to_inr)
    return None if cost is None else Usual(
        highest_inr=cost.full_inr, call_inr=cost.all_inr / cost.calls, dearer=cost.dearer)


# Below this a difference is one of rounding each call to the ledger's places.
_ROUNDING: Final = 0.01


def _now(cost: CallCost, live: UsagePrices) -> float:
    return float(llm_cost_usd(cost["input_tokens"], cost["output_tokens"],
                              live.input_usd_per_mtok, live.output_usd_per_mtok))
