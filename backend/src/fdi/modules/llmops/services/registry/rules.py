"""What a registry row is and may be (registry R1/R3): the Audit subjects of
the two registries, the Operation a row serves, its eval fingerprint, and
the model-config rules and prices. Pure functions of a row and the settings.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any, Final

import structlog

from fdi.modules.llmops.domain.gate import PROMPT_OPERATION
from fdi.modules.llmops.repository import RegistryKind
from fdi.platform.config import Settings
from fdi.shared.llm.call import Operation

log = structlog.get_logger(__name__)

PROMPT_SUBJECT = "llm_prompt_version"
MODEL_SUBJECT: Final = "llm_model_config"


def operation_for(kind: RegistryKind, row: Any) -> Operation | None:
    """The Operation a registry row serves: a model config's own; a prompt's
    by `PROMPT_OPERATION` (None for a name no operation uses)."""
    if kind == "model":
        return Operation(row.operation)
    return PROMPT_OPERATION.get(row.prompt_name)


def draft_fingerprint(kind: RegistryKind, row: Any) -> str:
    """What makes eval evidence stale when it changes (spec sec 5.4): a
    prompt draft's text hash; a model draft's (deployment, model,
    temperature, prices), hashed -- model drafts are edited in place and have
    no hash of their own. The eval job records it; approval recomputes it."""
    if kind == "prompt":
        return str(row.hash)
    fields = [row.deployment, row.model, float(row.temperature),
              None if row.input_usd_per_mtok is None else str(row.input_usd_per_mtok),
              None if row.output_usd_per_mtok is None else str(row.output_usd_per_mtok)]
    return hashlib.sha256(json.dumps(fields).encode("utf-8")).hexdigest()[:12]


# --- model-config rules and prices (R3) -----------------------------------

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


def live_model_prices(
    live: Mapping[str, Any], settings: Settings
) -> dict[str, tuple[float, float]]:
    """{model: (input, output) USD per 1M tokens} for every model a call
    may be made with now: each live config's model at its prices (a missing
    price at the settings one, as the resolver does), plus the settings model
    when an Operation has no live config. Two configs of one model at
    different prices keep the dearer of each (logged). This is what
    `fdi-agent setup-langfuse` gives Langfuse."""
    fallback = (settings.llm_input_cost_per_mtok_usd, settings.llm_output_cost_per_mtok_usd)
    out: dict[str, tuple[float, float]] = {}
    for op in Operation:
        row = live.get(op.value)
        if row is None:
            out.setdefault(settings.gpt_model, fallback)
            continue
        price = (
            float(row.input_usd_per_mtok) if row.input_usd_per_mtok is not None else fallback[0],
            float(row.output_usd_per_mtok) if row.output_usd_per_mtok is not None
            else fallback[1],
        )
        have = out.get(row.model)
        if have is not None and have != price:
            log.warning("llm_registry.model_priced_twice", model=row.model,
                        prices=[have, price])
            price = (max(have[0], price[0]), max(have[1], price[1]))
        out[row.model] = price
    return out
