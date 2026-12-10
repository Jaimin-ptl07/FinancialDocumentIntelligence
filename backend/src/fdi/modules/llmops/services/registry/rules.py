"""What a registry row is (registry R1/R3): the Audit subject and name of a
row of either registry, the Operation it serves, its eval fingerprint, and
the prices of the live model configs (`live_model_prices`, which reads the
settings' fallback prices and logs a model priced twice). The pure
model-config rules are `fdi.modules.llmops.domain.model_config`.
"""

from __future__ import annotations

import hashlib
import json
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


def subject_of(kind: RegistryKind) -> str:
    return PROMPT_SUBJECT if kind == "prompt" else MODEL_SUBJECT


def name_of(kind: RegistryKind, row: Any) -> str:
    return str(row.prompt_name if kind == "prompt" else row.operation)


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


# --- model prices (R3) ---------------------------------------------------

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
