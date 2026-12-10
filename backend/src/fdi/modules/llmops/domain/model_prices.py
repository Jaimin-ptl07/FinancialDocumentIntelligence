"""Known Azure OpenAI list prices, USD per 1M tokens (registry R1, spec
section 10.2). Pre-fills a model config's prices so approval never prices a
call at 0. Global Standard deployment, input then output.

Source: Azure Retail Prices API (https://prices.azure.com/api/retail/prices,
serviceName 'Foundry Models'), checked 2026-12-02, and the page
https://azure.microsoft.com/en-us/pricing/details/azure-openai/. The API
lists gpt-4o-mini only at Data Zone rates (0.165 / 0.66); Data Zone is a flat
1.1x of Global, so the Global figures here are 0.15 / 0.60.

Pure (`fdi.core` law): no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

PRICES_AS_OF: Final = "2026-12-02"

KNOWN_PRICES: Final[Mapping[str, tuple[float, float]]] = {
    "gpt-4.1": (2.0, 8.0),
    "gpt-4.1-mini": (0.4, 1.6),
    "gpt-4.1-nano": (0.1, 0.4),
    "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.6),
}

_BUILD_DATE = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def known_prices(model: str) -> tuple[float, float] | None:
    """(input, output) USD per 1M tokens, or None for an unknown model.
    Case-insensitive; a trailing `-YYYY-MM-DD` build date is ignored."""
    return KNOWN_PRICES.get(_BUILD_DATE.sub("", model.strip().lower()))
