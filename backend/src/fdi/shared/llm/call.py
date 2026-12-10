"""What a model call IS -- its operation, its prompt and where in a run it
happened (LLM observability O1, spec docs/superpowers/specs/2026-12-02-llm-
observability-design.md §5.1).

Every Azure OpenAI call states a `CallMeta`: the clients require it, the
model-call policy carries it onto the call's span, and the usage ledger
records it. Cost, failures and latency can then be broken down by
operation, prompt version and run step in plain SQL, and a change in a
prompt's text is visible as a change of `prompt_hash` even before anyone
bumps its version.

`Prompt` lives here, not in `fdi.modules.agents.prompts`, because some
prompts belong to lower modules (the extraction, FOG-mapping, semantic and
judge system prompts): they need a hash too, and they cannot import agents
(module order, rule 4).
The agent prompts module re-exports it.

Pure (`domain` law): no I/O, no clock, no tracing import.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class Operation(StrEnum):
    """The kind of model call. A specialist's tool-loop turn is
    `<specialist>.turn`; the rest name one fixed purpose."""

    UNDERSTAND = "understand"
    PLAN = "plan"
    RESEARCH_TURN = "research.turn"
    EXTRACTION_TURN = "extraction.turn"
    ANALYTICS_TURN = "analytics.turn"
    COMPARISON_TURN = "comparison.turn"
    VERIFY_QUALITATIVE = "verify.qualitative"
    SYNTHESIZE = "synthesize"
    REPORT_WRITE = "report.write"
    ASK_TURN = "ask.turn"
    SEMANTIC_CLASSIFY = "semantic.classify"
    FOG_MAPPING = "fog.mapping"
    EXTRACT_FIELD = "extract.field"
    EVAL_JUDGE = "eval.judge"


# The specialist tool-loop turns, by specialist name.
SPECIALIST_TURNS: Final[Mapping[str, Operation]] = {
    "research": Operation.RESEARCH_TURN,
    "extraction": Operation.EXTRACTION_TURN,
    "analytics": Operation.ANALYTICS_TURN,
    "comparison": Operation.COMPARISON_TURN,
}

# The JSON-repair second attempt of a structured call.
REPAIR: Final = "repair"

PROMPT_HASH_CHARS: Final = 12


def prompt_hash(template: str) -> str:
    """sha256 of a prompt's TEMPLATE text (before any formatting), first 12
    hex characters. Changes exactly when the template's text changes."""
    return hashlib.sha256(template.encode("utf-8")).hexdigest()[:PROMPT_HASH_CHARS]


@dataclass(frozen=True)
class ModelChoice:
    """One version of an operation's model config (registry R1): which Azure
    deployment serves it, at what temperature and list price."""

    version: int
    deployment: str
    model: str
    temperature: float
    input_usd_per_mtok: float
    output_usd_per_mtok: float


@dataclass(frozen=True)
class CallMeta:
    """One model call's identity. `prompt_version` 0 means an unversioned
    prompt (pre-Phase-2): `prompt_hash` still tells its texts apart."""

    operation: Operation
    prompt_name: str
    prompt_version: int
    prompt_hash: str
    agent: str | None = None
    task_id: str | None = None
    step: int | None = None
    attempt_of: str | None = None
    # The caller parses the reply as a JSON object (O2): when it is prose
    # instead, the call's span says `fdi.llm.json_ok = False` -- the detector
    # for findings that were silently dropped.
    json_reply: bool = False
    # None means the client's own settings, as before the registry.
    model: ModelChoice | None = None


@dataclass(frozen=True)
class Prompt:
    """A versioned prompt template. Changing `text` means bumping `version`
    (ADR-0011); `hash` catches the change either way."""

    name: str
    version: int
    text: str

    @property
    def hash(self) -> str:
        return prompt_hash(self.text)

    def meta(self, operation: Operation, *, agent: str | None = None,
             task_id: str | None = None, step: int | None = None,
             attempt_of: str | None = None, json_reply: bool = False,
             model: ModelChoice | None = None) -> CallMeta:
        """The CallMeta of one call made with this prompt."""
        return CallMeta(operation=operation, prompt_name=self.name,
                        prompt_version=self.version, prompt_hash=self.hash, agent=agent,
                        task_id=task_id, step=step, attempt_of=attempt_of,
                        json_reply=json_reply, model=model)


def require_meta(meta: object) -> CallMeta:
    """A test double's check that its caller said what the call is."""
    if not isinstance(meta, CallMeta):
        raise AssertionError(f"model call without CallMeta (meta={meta!r}): every call "
                             "site must pass meta=...")
    return meta


# --------------------------------------------------------------------------
# Structured replies
# --------------------------------------------------------------------------


_FENCE: Final = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def json_object(content: str | None) -> dict[str, object] | None:
    """The JSON object a model replied with, tolerating code fences and
    prose around it. None when there is none."""
    if not content:
        return None
    text = _FENCE.sub("", content.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        body = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return body if isinstance(body, dict) else None
