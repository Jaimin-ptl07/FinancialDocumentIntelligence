"""Section classification types. Pure -- no SDK import, no I/O.

`SectionType` is the closed 8-way label set the semantic stage coerces an LLM's
free-text response into. `build_snippet` truncates a section's paragraphs into
the bounded text sent to the classifier. `CLASSIFY_PROMPT` is the classifier's
system prompt: here, not in the platform client, so the stage can name and hash
it in the call's `CallMeta` without importing the client.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from fdi.shared.llm.call import Prompt
from fdi.shared.llm.pricing import LlmCallUsage


class SectionType(StrEnum):
    BALANCE_SHEET = "BALANCE_SHEET"
    INCOME_STATEMENT = "INCOME_STATEMENT"
    CASH_FLOW = "CASH_FLOW"
    NOTES = "NOTES"
    MDNA = "MDNA"
    AUDITORS_REPORT = "AUDITORS_REPORT"
    DIRECTORS_REPORT = "DIRECTORS_REPORT"
    OTHER = "OTHER"


# Unversioned (0): its hash tells its texts apart until Phase 2 versions it.
CLASSIFY_PROMPT = Prompt("semantic_classify", 0, (
    "You classify a section of a financial statement by its heading and text. "
    "Respond with exactly one of these labels, uppercase, nothing else: "
    "BALANCE_SHEET, INCOME_STATEMENT, CASH_FLOW, NOTES, MDNA, AUDITORS_REPORT, "
    "DIRECTORS_REPORT, OTHER."
))

# Asked with an empty text, only to see whether the service answers.
CHECK_HEADING: Final = "Notes to the financial statements"

# This module's contribution to the prompt catalogue (R3.3): the composition
# root (`fdi.workers.composition.ALL_PROMPTS`) assembles every module's `PROMPTS`.
PROMPTS: tuple[Prompt, ...] = (CLASSIFY_PROMPT,)


@dataclass(frozen=True)
class ClassifyResult:
    """One SemanticClient.classify() call's outcome: the coerced label plus
    the LLM usage that produced it (costing feature). `usage` is None from
    every fake/test double -- SemanticStage.run only records a usage event
    when it is present."""

    label: str
    usage: LlmCallUsage | None = None


def build_snippet(paragraphs: list[str], max_chars: int = 2000) -> str:
    """Join paragraphs with newlines and truncate to `max_chars`."""
    return "\n".join(paragraphs)[:max_chars]
