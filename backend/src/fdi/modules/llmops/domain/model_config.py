"""The model-config rules (registry R3): what a model config must hold to go
live, and the deployment-name pattern the API checks at save. Pure.
"""

from __future__ import annotations

import re
from typing import Any, Final

MAX_TEMPERATURE = 2.0  # Azure OpenAI's chat-completions range is 0..2
# An Azure OpenAI deployment name: letters, digits, `.`, `_`, `-`, at most 64
# characters (llm_model_config.deployment is varchar(64)), starting with a
# letter or digit. The API checks it at save (422); this module at approval,
# rollback and import.
DEPLOYMENT_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
DEPLOYMENT_PROBLEM: Final = ("deployment must be 1-64 letters, digits, '.', '_' or '-', "
                             "starting with a letter or digit")


def validate_model_config(row: Any) -> list[str]:
    """What stops a model config (a `ModelConfigRow` or anything shaped like
    one) from being approved; empty when nothing does (spec sec 10.2: prices
    are required, so the ledger and the spend cap never price a call at 0).
    Pure: R4 calls it at approval."""
    problems: list[str] = []
    prices = (row.input_usd_per_mtok, row.output_usd_per_mtok)
    if any(p is None for p in prices):
        problems.append("prices are required")
    elif any(p < 0 for p in prices):
        problems.append("prices must not be negative")
    if not (row.deployment or "").strip():
        problems.append("deployment is required")
    elif re.fullmatch(DEPLOYMENT_PATTERN[1:-1], row.deployment) is None:
        problems.append(DEPLOYMENT_PROBLEM)
    if not (row.model or "").strip():
        problems.append("model is required")
    temperature = row.temperature
    if temperature is None or not 0 <= float(temperature) <= MAX_TEMPERATURE:
        problems.append("temperature must be between 0 and 2")
    return problems
