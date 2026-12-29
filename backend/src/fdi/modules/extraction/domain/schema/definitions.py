"""What an Extraction schema is made of: the allowed data types, origins,
basis preferences and limits, the standard schema's uuid5 namespace, the
`Derivation`, `GroupDefinition` and `FieldDefinition` records and
`SchemaInputError`. Cut out of `fdi.modules.extraction.domain.schema`;
bodies verbatim."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

DATA_TYPES: Final = frozenset(
    {"string", "integer", "decimal", "date", "enum", "text", "list", "boolean"}
)
NUMERIC_DATA_TYPES: Final = frozenset({"decimal", "integer"})
BASIS_PREFERENCES: Final = frozenset({"standalone", "consolidated", "both"})
ORIGINS: Final = frozenset({"extracted", "derived"})
DERIVATION_METHODS: Final = frozenset({"sum", "diff"})
VALIDATION_RULES: Final = frozenset({"min", "max", "non_negative", "pattern", "allowed_values"})

STATEMENT_LABELS: Final = {
    "profit_and_loss": "Profit and Loss",
    "assets": "Assets",
    "liabilities": "Liabilities",
    "equity": "Equity",
    "cash_flow": "Cash Flow",
    "balance_sheet": "Balance Sheet",
    "notes": "Notes to Accounts",
}

MAX_FIELDS: Final = 2000
MAX_GROUPS: Final = 200
MAX_NAME: Final = 200
MAX_TEXT: Final = 4000
MAX_LIST: Final = 50
TAG_RE: Final = re.compile(r"^[A-Za-z0-9_./-]{1,64}$")
GROUP_KEY_RE: Final = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

# uuid5 namespace for the FDI standard schema's Field ids. NEVER change it:
# every cached read of a standard Field is keyed by the id derived from it.
STANDARD_FIELD_NAMESPACE: Final = uuid.UUID("5b0f2c1e-4d6a-4c55-9a3f-0f4d1e2a7c11")

DEFAULT_REVIEW_THRESHOLD: Final = 0.60
"""Confidence below which a value is marked `needs_review` unless the schema
sets its own -- `fdi.modules.facts.domain.confidence.REVIEW`, today's engine's band edge."""


@dataclass(frozen=True)
class Derivation:
    """`sum`: Σ weight·input. `diff`: first input minus the rest. Inputs are
    Field tags of the same schema version."""

    method: str
    inputs: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class GroupDefinition:
    """One retrieval group: one retrieval per run, and one model call
    or more (`fdi.modules.extraction.domain.batches`)."""

    key: str
    title: str
    retrieval_query: str
    locator_keywords: tuple[str, ...] = ()
    basis_preference: str = "standalone"
    statement: str | None = None


@dataclass(frozen=True)
class FieldDefinition:
    field_id: str
    name: str
    data_type: str
    instructions: str
    description: str = ""
    unit: str | None = None
    statement: str | None = None
    group: str | None = None
    tag: str | None = None
    aliases: tuple[str, ...] = ()
    note_aliases: tuple[str, ...] = ()
    periods: tuple[str, ...] = ()
    allowed_values: tuple[str, ...] = ()
    origin: str = "extracted"
    derivation: Derivation | None = None
    required: bool = False
    validation: Mapping[str, object] = field(default_factory=dict)
    extra: Mapping[str, object] = field(default_factory=dict)


class SchemaInputError(ValueError):
    """A Field or group as submitted cannot be accepted. `errors` holds one
    path-prefixed message per problem."""

    def __init__(self, errors: Sequence[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = list(errors)
