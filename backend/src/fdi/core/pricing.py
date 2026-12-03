"""Pure OCR/LLM cost calculation, and the `LlmCallUsage` data shape every
platform LLM client (agent/extractor/semantic) returns alongside its
payload. No I/O, no config object, no clock -- costs are computed from
already-known counts and a caller-supplied price, per
docs/superpowers/specs/2026-07-28-costing-feature-design.md sec 2 decision
2: INR is always computed at READ time from the currently configured
price, never persisted per event."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Final

USD_PLACES: Final = Decimal("0.00000001")  # llm_usage_event.cost_usd is numeric(14,8)


@dataclass(frozen=True)
class LlmCallUsage:
    """One real chat.completions.create() call's cost-relevant facts."""

    model: str
    input_tokens: int
    output_tokens: int
    duration_ms: int
    # How many requests the model-call policy made for this one call (S10):
    # 1 unless a transient failure was retried. Tokens are the successful
    # attempt's -- Azure does not bill a 429.
    attempts: int = 1
    # What Azure actually served and where the call sits in its trace (LLM
    # observability O1). None from a fake, or a reply that leaves one out.
    deployment: str | None = None
    model_version: str | None = None  # resp.model: the model build served
    finish_reason: str | None = None
    tool_calls: int | None = None  # how many the reply asked for
    trace_id: str | None = None  # hex, of the call's `model.call` span
    span_id: str | None = None
    # Registry R2: the pinned model config the call ran under and what it cost
    # at that config's list prices (USD). None when the call used the client's
    # own settings -- no config, no price.
    model_config_version: int | None = None
    cost_usd: Decimal | None = None


def ocr_cost_inr(page_count: int, price_per_page_inr: float) -> float:
    return page_count * price_per_page_inr


def llm_cost_usd(
    input_tokens: int,
    output_tokens: int,
    input_usd_per_mtok: float | Decimal,
    output_usd_per_mtok: float | Decimal,
) -> Decimal:
    """What one call cost in USD at a model config's list prices (registry
    R3), exact to the ledger's 8 places. A float price is read as the decimal
    it prints as (`Decimal(str(p))`), never its binary expansion."""
    price_in = Decimal(str(input_usd_per_mtok))
    price_out = Decimal(str(output_usd_per_mtok))
    usd = (input_tokens * price_in + output_tokens * price_out) / 1_000_000
    return usd.quantize(USD_PLACES)


def llm_cost_inr(
    input_tokens: int,
    output_tokens: int,
    *,
    input_usd_per_mtok: float,
    output_usd_per_mtok: float,
    usd_to_inr: float,
) -> float:
    input_inr_per_mtok = input_usd_per_mtok * usd_to_inr
    output_inr_per_mtok = output_usd_per_mtok * usd_to_inr
    return (
        input_tokens * input_inr_per_mtok + output_tokens * output_inr_per_mtok
    ) / 1_000_000
